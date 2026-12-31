"""Signing in here with an account on another instance (spec section 16.2, the relying side).

The home instance only replaces the password of an account whose owner linked it. It never
creates or finds an account in any other way, and only instances that an administrator lists
as trusted are believed.

Whoever uses the sign-in page is a stranger. So nothing in it depends on whether an instance
is trusted or an identity is linked: the browser is sent to any address that was typed, only
the way back is checked, and every failure there looks the same and takes the same time.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from urllib.parse import urlencode

from prometheus_client import Counter
from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.federation.errors import HomeLoginError
from cognis.core.federation.gate import FederationInactiveError, FederationRateLimitedError
from cognis.core.federation.home_links import home_identities
from cognis.core.federation.identity import (
    FederatedHandle,
    InstanceOrigin,
    InvalidIdentityError,
    canonicalize_origin,
    handle_origin,
    origin_authority,
    parse_handle,
)
from cognis.core.federation.instances import dialect_insert, ensure_instance, utc_now
from cognis.core.federation.key_source import client_network
from cognis.core.federation.login_protocol import (
    CALLBACK_PATH,
    CLIENT_TOKEN_TYPE,
    ID_TOKEN_TYPE,
    MAX_ANSWER_BYTES,
    TOKEN_PATH,
    AuthorizationRequest,
    AuthorizationResponse,
    CodeExchange,
    code_challenge,
    new_secret,
)
from cognis.core.federation.policy import FederationState
from cognis.core.federation.sealed import SealedStep, Sealer
from cognis.core.federation.service import FederationRuntime, FederationService
from cognis.core.federation.tokens import FederationAuthError
from cognis.core.federation.transport import FederationUnreachableError
from cognis.core.federation.wire import load_json_object
from cognis.logging import get_logger
from cognis.security import RequestRateLimiter
from cognis.store.federation_models import FederationHomeLinkRow, FederationInstanceRow
from cognis.store.models import User
from cognis.store.queries import lock_user

logger = get_logger(__name__)

# How long the person may take on the home instance, and the browser after that.
ATTEMPT_SECONDS = 600
RETURN_SECONDS = 120
# Every failed sign-in is answered this long after it began. Otherwise its time would tell
# whether the instance was asked, and so whether it is trusted.
ANSWER_SECONDS = 8.0
# Sign-ins that one client can bring back per minute. Each one can make this instance ask
# another one.
RETURNS_PER_MINUTE = 20

HOME_LOGINS = Counter(
    "cognis_federation_home_logins_total",
    "Sign-ins with a home instance by outcome",
    ["outcome"],
)

_LOCAL_PATH = re.compile(r"/(?![/\\])[!-~]{0,1000}")


class LoginAttempt(SealedStep):
    """A sign-in that this browser started, or the linking of a home identity."""

    # Whom the browser was sent to, and who has to come back from there if that was typed.
    home: InstanceOrigin
    username: str | None
    state: str
    nonce: str
    verifier: str
    return_to: str
    # Only for linking: the account, as it was when its owner confirmed the password.
    account: str | None = None
    auth_version: int | None = None


class LoginReturn(SealedStep):
    """An attempt that came back with a code."""

    attempt: LoginAttempt
    code: str


@dataclass(frozen=True, slots=True)
class Landing:
    """What to do with a browser that came back from the home instance."""

    # Path of the web app that goes on.
    location: str
    # What the browser keeps for that. Null ends the attempt.
    sealed: str | None = None
    # Whether it belongs to the attempt of this browser. Otherwise that attempt goes on.
    known: bool = True


class HomeLoginFailedError(Exception):
    """The sign-in did not work. The reason is for logs and metrics, never for the browser."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class HomeLogins:
    """Signs people in with their home instance. Exists also while federation is inactive."""

    session_factory: async_sessionmaker[AsyncSession]
    federation: FederationService
    sealer: Sealer
    monotonic: Callable[[], float] = time.monotonic
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    returns: RequestRateLimiter = field(
        default_factory=lambda: RequestRateLimiter(write_requests_per_minute=RETURNS_PER_MINUTE)
    )

    async def open(self) -> InstanceOrigin:
        """Return this instance's own address while people can sign in this way.

        Raises :class:`FederationInactiveError` while no instance could vouch for anybody.
        """
        origin = self.offered_at(await self.federation.policy.read())
        if origin is None:
            raise FederationInactiveError
        return origin

    def offered_at(self, state: FederationState) -> InstanceOrigin | None:
        """Return the only address at which a browser can start, or None while it cannot.

        The home instance sends the browser back there, so what it keeps must belong there.
        """
        runtime = self.federation.runtime
        return runtime.local.origin if runtime is not None and state.accepts_logins else None

    # --- The way there ---

    def start(self, home: str, return_to: str) -> tuple[str, str]:
        """Return the address that the browser opens next, and what it has to keep.

        ``home`` is a handle or a host, as it was typed. Whether the instance is trusted is
        not told, and it is not contacted.
        """
        origin, username = self._parse_home(home)
        return self._begin(origin, username, return_to=return_to)

    async def start_linking(self, account: User, home: str) -> tuple[str, str]:
        """Start to link ``home`` to an account whose owner just confirmed the password."""
        origin, username = self._parse_home(home)
        if username is None:
            raise HomeLoginError(
                422,
                "validation_error",
                "Enter your complete handle, like @name@cognis.example.org.",
            )
        if not await self._accepts(origin):
            raise _not_trusted(origin)
        return self._begin(origin, username, return_to="/", account=account)

    def _begin(
        self,
        home: InstanceOrigin,
        username: str | None,
        *,
        return_to: str,
        account: User | None = None,
    ) -> tuple[str, str]:
        attempt = LoginAttempt(
            expires_at=self.sealer.expiry(ATTEMPT_SECONDS),
            home=home,
            username=username,
            state=new_secret(),
            nonce=new_secret(),
            verifier=new_secret(),
            return_to=return_to if _LOCAL_PATH.fullmatch(return_to) else "/",
            account=account.email if account else None,
            auth_version=account.auth_version if account else None,
        )
        request = AuthorizationRequest(
            client=self._runtime().local.origin,
            state=attempt.state,
            nonce=attempt.nonce,
            challenge=code_challenge(attempt.verifier),
        )
        return request.url(home), self.sealer.seal(attempt)

    def _parse_home(self, value: str) -> tuple[InstanceOrigin, str | None]:
        """Read a handle, a host or an address that somebody typed."""
        value = value.strip()
        username = None
        try:
            if "@" in value:
                handle = parse_handle(value)
                origin, username = handle_origin(handle), handle.username
            else:
                host = value.removeprefix("https://").removesuffix("/")
                origin = canonicalize_origin(f"https://{host}")
        except InvalidIdentityError:
            raise HomeLoginError(
                422,
                "validation_error",
                "Enter the address of your home Cognis, like cognis.example.org, or your handle "
                "there, like @name@cognis.example.org.",
            ) from None
        if origin == self._runtime().local.origin:
            raise HomeLoginError(
                422, "validation_error", "This is the address of this Cognis, not of another one."
            )
        return origin, username

    # --- The way back ---

    def receive(self, query: bytes, sealed: str | None) -> Landing:
        """Take what the home instance sent with the browser, out of the address at once."""
        attempt = self.sealer.open(LoginAttempt, sealed)
        try:
            response = AuthorizationResponse.parse(query)
        except ValueError:
            response = None
        if (
            attempt is None
            or response is None
            # Another browser or another attempt started this one.
            or response.state != attempt.state
            # Somebody else answers than who was asked (RFC 9207).
            or response.issuer != attempt.home
        ):
            return Landing("/login?home=failed", known=False)
        if response.code is None:
            return Landing(_landing(attempt, "cancelled"))
        returned = LoginReturn(
            expires_at=self.sealer.expiry(RETURN_SECONDS), attempt=attempt, code=response.code
        )
        return Landing(_landing(attempt, "return"), sealed=self.sealer.seal(returned))

    def returned(self, sealed: str | None, *, linking: bool) -> LoginReturn:
        """Open what :meth:`receive` sealed, or raise :class:`HomeLoginError`."""
        returned = self.sealer.open(LoginReturn, sealed)
        if returned is None or (returned.attempt.account is not None) != linking:
            raise HomeLoginError(
                409,
                "home_login_expired",
                "This sign-in has ended, or it began in another browser. Start again.",
            )
        return returned

    async def prove(self, returned: LoginReturn, *, client_ip: str) -> FederatedHandle:
        """Ask the home instance who came back.

        Raises :class:`HomeLoginFailedError`, or :class:`FederationRateLimitedError` above the
        limit of this client. Hold no database session.
        """
        if not await self.returns.allow(user_key=client_network(client_ip), path="", method="POST"):
            raise FederationRateLimitedError
        attempt = returned.attempt
        if not await self._accepts(attempt.home):
            raise HomeLoginFailedError("not_trusted")
        runtime = self._runtime()
        try:
            async with asyncio.timeout(ANSWER_SECONDS):
                token = await self._exchange(runtime, attempt, returned.code)
                proven = await runtime.login_verifier.verify_token(
                    token,
                    token_type=ID_TOKEN_TYPE,
                    claims=("sub", "nonce"),
                    client_ip=client_ip,
                    is_accepted=lambda issuer: self._accepts(attempt.home, issuer),
                )
        except (FederationUnreachableError, TimeoutError):
            raise HomeLoginFailedError("unreachable") from None
        except FederationAuthError:
            raise HomeLoginFailedError("invalid_token") from None
        if proven.claims["nonce"] != attempt.nonce:
            raise HomeLoginFailedError("wrong_nonce")
        try:
            person = parse_handle(proven.claims["sub"])
        except InvalidIdentityError:
            raise HomeLoginFailedError("invalid_token") from None
        # An instance speaks only for its own people.
        if handle_origin(person) != proven.issuer:
            raise HomeLoginFailedError("invalid_token")
        return person

    async def _exchange(self, runtime: FederationRuntime, attempt: LoginAttempt, code: str) -> str:
        origin = runtime.local.origin
        exchange = CodeExchange(
            code=code,
            verifier=attempt.verifier,
            redirect_uri=f"{origin}{CALLBACK_PATH}",
            assertion=await runtime.signer.sign_token(
                CLIENT_TOKEN_TYPE, audience=attempt.home, claims={"sub": origin}
            ),
        )
        answer = await runtime.client.request(
            attempt.home,
            "POST",
            TOKEN_PATH,
            body=exchange.body(),
            headers={
                "Accept": "application/json",
                "Content-Type": "application/x-www-form-urlencoded",
            },
            max_response_bytes=MAX_ANSWER_BYTES,
            counted=False,
        )
        if answer.status != 200:
            raise HomeLoginFailedError(f"http_{answer.status}")
        try:
            token = load_json_object(answer.body).get("id_token")
        except ValueError:
            token = None
        if not isinstance(token, str):
            raise HomeLoginFailedError("invalid_answer")
        return token

    async def _accepts(self, home: InstanceOrigin, issuer: InstanceOrigin | None = None) -> bool:
        """Whether ``home`` may say who signs in, and ``issuer``, if given, is that instance."""
        state = await self.federation.policy.read()
        return state.accepts_logins_from(home) and issuer in (None, home)

    # --- The account ---

    async def account(
        self, session: AsyncSession, attempt: LoginAttempt, person: FederatedHandle
    ) -> User:
        """Return the account that the person may sign in to, locked until the commit.

        Trust, the link and the account are read again, because the person may have taken
        minutes. Raises :class:`HomeLoginFailedError`.
        """
        if attempt.username not in (None, person.username):
            raise HomeLoginFailedError("another_person")
        email = await session.scalar(_linked_to(person))
        if email is None:
            raise HomeLoginFailedError("not_linked")
        user = await lock_user(session, email, no_key=True)
        if user is None or await session.scalar(_linked_to(person)) != email:
            raise HomeLoginFailedError("not_linked")
        if not user.is_active or user.role == "system":
            raise HomeLoginFailedError("account_disabled")
        state = await self.federation.policy.read_in(session, hold=True)
        if not state.accepts_logins_from(attempt.home):
            raise HomeLoginFailedError("not_trusted")
        return user

    async def link(
        self, session: AsyncSession, attempt: LoginAttempt, person: FederatedHandle
    ) -> None:
        """Link the person to the account that started the attempt. The caller commits.

        Raises :class:`HomeLoginError`.
        """
        assert attempt.account is not None
        if attempt.username != person.username:
            raise HomeLoginError(
                409,
                "home_identity_differs",
                f"You are signed in there as {person}. Sign in there with the account that you "
                "want to link, and start again.",
            )
        user = await lock_user(session, attempt.account, no_key=True)
        # Unlinking, a new password and signing out everywhere end what began before.
        if user is None or not user.is_active or user.auth_version != attempt.auth_version:
            raise HomeLoginError(409, "home_login_expired", "This request has ended. Start again.")
        state = await self.federation.policy.read_in(session, hold=True)
        if not state.accepts_logins_from(attempt.home):
            raise _not_trusted(attempt.home)
        linked = (await home_identities(session, [user.email])).get(user.email)
        if linked is not None:
            raise HomeLoginError(
                409, "home_identity_exists", f"Your account is already linked to {linked}."
            )
        # Another account may link the same person at this moment. The database decides.
        email = await session.scalar(
            dialect_insert(session, FederationHomeLinkRow)
            .values(
                user_email=user.email,
                instance_id=await ensure_instance(session, attempt.home),
                username=person.username,
                linked_at=utc_now(),
            )
            .on_conflict_do_nothing(index_elements=["instance_id", "username"])
            .returning(FederationHomeLinkRow.user_email)
        )
        if email is None:
            raise HomeLoginError(
                409, "home_identity_taken", f"{person} is linked to another account here."
            )

    def log_failure(self, home: InstanceOrigin, reason: str) -> None:
        """Write down why :meth:`prove` or :meth:`account` failed. Nothing else says it."""
        logger.info(
            "A sign-in with a home instance failed",
            extra={"extra_data": {"instance": home, "reason": reason}},
        )

    async def fail(self, started: float, home: InstanceOrigin, reason: str) -> None:
        """Record a failed sign-in, and wait until its answer tells nothing by its time.

        ``started`` is when it began, by :attr:`monotonic`. Hold no database session. The
        counter is public, so it changes only after the wait and does not give the reason.
        """
        self.log_failure(home, reason)
        await self.sleep(max(0.0, started + ANSWER_SECONDS - self.monotonic()))
        HOME_LOGINS.labels(outcome="failed").inc()

    def _runtime(self) -> FederationRuntime:
        if self.federation.runtime is None:
            raise FederationInactiveError
        return self.federation.runtime


def _landing(attempt: LoginAttempt, outcome: str) -> str:
    if attempt.account is not None:
        return f"/settings?{urlencode({'tab': 'account', 'home': outcome})}"
    return f"/login?{urlencode({'home': outcome, 'returnTo': attempt.return_to})}"


def _not_trusted(home: InstanceOrigin) -> HomeLoginError:
    return HomeLoginError(
        403,
        "home_not_trusted",
        f"This Cognis does not accept sign-ins from {origin_authority(home)}. An administrator "
        "can add it to the trusted instances.",
    )


def _linked_to(person: FederatedHandle) -> Select[tuple[str]]:
    """Select the account that the person is linked to."""
    return (
        select(FederationHomeLinkRow.user_email)
        .join(
            FederationInstanceRow,
            FederationInstanceRow.instance_id == FederationHomeLinkRow.instance_id,
        )
        .where(
            FederationInstanceRow.origin == handle_origin(person),
            FederationHomeLinkRow.username == person.username,
        )
    )
