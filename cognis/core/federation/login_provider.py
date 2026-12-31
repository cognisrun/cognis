"""Telling another instance who signs in there (spec section 16.2, the side of the home).

The other instance learns the person's handle once, after the person agreed on a page here
that names it. Nothing else is issued: no access token, no profile, no further scope.
"""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass
from datetime import timedelta

from pydantic import BaseModel
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.federation.errors import HomeLoginError
from cognis.core.federation.gate import FederationInactiveError
from cognis.core.federation.identity import FederatedHandle, InstanceOrigin, origin_authority
from cognis.core.federation.instances import as_utc, utc_now
from cognis.core.federation.login_protocol import (
    CALLBACK_PATH,
    CODE_LIFETIME_SECONDS,
    ID_TOKEN_TYPE,
    AuthorizationRequest,
    AuthorizationResponse,
    CodeExchange,
    code_challenge,
    new_secret,
)
from cognis.core.federation.sealed import SealedStep, Sealer
from cognis.core.federation.service import FederationRuntime, FederationService
from cognis.store.federation_models import FederationLoginCodeRow
from cognis.store.queries import get_active_user, lock_user
from cognis.store.usernames import lock_username

# Long enough to sign in here first.
REQUEST_SECONDS = 600


class PendingRequest(SealedStep):
    """A question of another instance that the person in this browser has not answered."""

    # Names it for the page that shows it, so that an answer never goes to a later question.
    request_id: str
    client: str
    state: str
    nonce: str
    challenge: str


class LoginConsent(BaseModel):
    """What the person has to decide."""

    request_id: str
    # The host of the instance that asks.
    instance: str
    # Email of the account that agrees. The answer names it and the handle again.
    account: str
    # What it gets to know. Null for an account that gets its username with the first answer.
    handle: str | None


class InvalidGrantError(Exception):
    """The code cannot be used. The other instance does not learn why."""


@dataclass(frozen=True, slots=True)
class LoginProvider:
    """Answers other instances for the people here who agreed."""

    session_factory: async_sessionmaker[AsyncSession]
    federation: FederationService
    sealer: Sealer

    def receive(self, query: bytes) -> str | None:
        """Seal the question that a browser brought. None for one that cannot be answered.

        Nobody has to be signed in for this, so it says nothing about who may ask.
        """
        runtime = self._runtime()
        try:
            request = AuthorizationRequest.parse(query)
        except ValueError:
            return None
        if request.client == runtime.local.origin:
            return None
        return self.sealer.seal(
            PendingRequest(
                expires_at=self.sealer.expiry(REQUEST_SECONDS),
                request_id=new_secret(),
                client=request.client,
                state=request.state,
                nonce=request.nonce,
                challenge=request.challenge,
            )
        )

    async def describe(self, email: str, sealed: str | None, *, client_ip: str) -> LoginConsent:
        """Return the question for the signed-in person, or raise :class:`HomeLoginError`.

        Hold no database session: this can ask the other instance who it is.
        """
        runtime = self._runtime()
        pending = await self._open(runtime, sealed, client_ip)
        async with self.session_factory() as session:
            user = await get_active_user(session, email)
        handle = None
        if user is not None and user.username is not None:
            handle = _handle(user.username, runtime)
        return LoginConsent(
            request_id=pending.request_id,
            instance=origin_authority(InstanceOrigin(pending.client)),
            account=email,
            handle=handle,
        )

    async def answer(
        self,
        email: str,
        sealed: str | None,
        *,
        request_id: str,
        account: str,
        handle: str | None,
        approved: bool,
        client_ip: str,
    ) -> str:
        """Return where the browser goes next: back to the instance that asked.

        ``request_id``, ``account`` and ``handle`` are what the page showed. Raises
        :class:`HomeLoginError`. Hold no database session.
        """
        runtime = self._runtime()
        pending = await self._open(runtime, sealed, client_ip)
        if pending.request_id != request_id:
            raise _no_request()
        if account != email:
            raise _account_changed()
        code = await self._issue(runtime, email, handle, pending) if approved else None
        response = AuthorizationResponse(runtime.local.origin, pending.state, code)
        return response.url(InstanceOrigin(pending.client))

    async def redeem(self, issuer: InstanceOrigin, exchange: CodeExchange) -> str:
        """Return the ID token for a code, or raise :class:`InvalidGrantError`.

        ``issuer`` proved who it is. The code is used up by the attempt, also by a wrong one.
        The account and the settings stay as they are here until that is written.
        """
        runtime = self._runtime()
        async with self.session_factory() as session:
            email = await session.scalar(
                select(FederationLoginCodeRow.user_email).where(
                    FederationLoginCodeRow.code_hash == _hash(exchange.code)
                )
            )
            user = None if email is None else await lock_user(session, email, no_key=True)
            state = await self.federation.policy.read_in(session, hold=True)
            code = (
                await session.execute(
                    delete(FederationLoginCodeRow)
                    .where(FederationLoginCodeRow.code_hash == _hash(exchange.code))
                    .returning(
                        FederationLoginCodeRow.auth_version,
                        FederationLoginCodeRow.client_origin,
                        FederationLoginCodeRow.code_challenge,
                        FederationLoginCodeRow.nonce,
                        FederationLoginCodeRow.expires_at,
                    )
                    .execution_options(synchronize_session=False)
                )
            ).one_or_none()
            await session.commit()
        if (
            code is None
            or user is None
            or not user.is_active
            or user.username is None
            or not state.active_toward(issuer)
            or user.auth_version != code.auth_version
            or as_utc(code.expires_at) <= utc_now()
            or code.client_origin != issuer
            or exchange.redirect_uri != f"{issuer}{CALLBACK_PATH}"
            or not hmac.compare_digest(code_challenge(exchange.verifier), code.code_challenge)
        ):
            raise InvalidGrantError
        return await runtime.signer.sign_token(
            ID_TOKEN_TYPE,
            audience=issuer,
            claims={"sub": _handle(user.username, runtime), "nonce": code.nonce},
        )

    async def clean_up(self) -> None:
        """Forget codes that nobody used in time, and with them who agreed to what."""
        async with self.session_factory() as session:
            await session.execute(
                delete(FederationLoginCodeRow)
                .where(FederationLoginCodeRow.expires_at <= utc_now())
                .execution_options(synchronize_session=False)
            )
            await session.commit()

    async def _open(
        self, runtime: FederationRuntime, sealed: str | None, client_ip: str
    ) -> PendingRequest:
        """Return the question if this instance answers whoever asked it."""
        pending = self.sealer.open(PendingRequest, sealed)
        if pending is None:
            raise _no_request()
        client = InstanceOrigin(pending.client)
        if not await self.federation.policy.is_active_toward(client):
            raise _not_allowed(client)
        if not await runtime.login_keys.is_instance(client, client_ip=client_ip):
            raise HomeLoginError(
                502,
                "federation_unreachable",
                f"No Cognis answers at {origin_authority(client)}. Try again in a few minutes.",
            )
        return pending

    async def _issue(
        self, runtime: FederationRuntime, email: str, handle: str | None, pending: PendingRequest
    ) -> str:
        code, client = new_secret(), InstanceOrigin(pending.client)
        async with self.session_factory() as session:
            user = await lock_user(session, email, no_key=True)
            if user is None or not user.is_active:
                raise _no_request()
            state = await self.federation.policy.read_in(session, hold=True)
            if not state.active_toward(client):
                raise _not_allowed(client)
            # The page showed no handle only if there was no username yet.
            if handle != (_handle(user.username, runtime) if user.username else None):
                raise _account_changed()
            # From now on another instance may know the person by this name.
            await lock_username(session, email)
            session.add(
                FederationLoginCodeRow(
                    code_hash=_hash(code),
                    user_email=email,
                    auth_version=user.auth_version,
                    client_origin=client,
                    code_challenge=pending.challenge,
                    nonce=pending.nonce,
                    expires_at=utc_now() + timedelta(seconds=CODE_LIFETIME_SECONDS),
                )
            )
            await session.commit()
        return code

    def _runtime(self) -> FederationRuntime:
        if self.federation.runtime is None:
            raise FederationInactiveError
        return self.federation.runtime


def _hash(code: str) -> str:
    return hashlib.sha256(code.encode("ascii")).hexdigest()


def _handle(username: str, runtime: FederationRuntime) -> str:
    return str(FederatedHandle(username, origin_authority(runtime.local.origin)))


def _not_allowed(client: InstanceOrigin) -> HomeLoginError:
    return HomeLoginError(
        403,
        "instance_not_allowed",
        f"This Cognis does not connect with {origin_authority(client)}.",
    )


def _account_changed() -> HomeLoginError:
    return HomeLoginError(
        409,
        "account_changed",
        "Your account here changed after this page opened. Reload the page to go on.",
    )


def _no_request() -> HomeLoginError:
    return HomeLoginError(
        404,
        "no_sign_in_request",
        "This sign-in request has ended. Go back to the Cognis that you want to sign in to "
        "and start again.",
    )
