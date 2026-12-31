"""Short handles of people here: what they claim, and whom WebFinger names (spec section 4.4).

A short handle is ``@name@domain`` on another domain than this instance's. The claim is kept
with the account and proves nothing. It counts for others only while its domain names the
person as well; :mod:`cognis.core.federation.people` checks that for people elsewhere.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel
from sqlalchemy import exists, false, select, true
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.federation.errors import FederationSharingError
from cognis.core.federation.identity import (
    FederatedHandle,
    InvalidIdentityError,
    handle_origin,
    origin_authority,
    parse_handle,
)
from cognis.core.federation.policy import FederationMode, FederationState
from cognis.core.federation.service import FederationRuntime, FederationService
from cognis.core.federation.transport import FederationUnreachableError
from cognis.core.federation.webfinger import (
    WEBFINGER_PATH,
    ask_domain,
    parse_account,
    webfinger_answer,
    webfinger_target,
)
from cognis.store.models import User
from cognis.store.queries import get_active_user

ShortHandleState = Literal[
    # Others find the person by it.
    "works",
    # Others may not look the person up at all, so they do not see the claim either.
    "hidden",
    # The domain names nobody, or its answer cannot be used.
    "not_found",
    # The domain names somebody else.
    "elsewhere",
    "unreachable",
    # An administrator here did not allow federation with this domain.
    "not_allowed",
]


class ShortHandleCheck(BaseModel):
    """Whether a person's short handle works, and what its domain has to serve for it."""

    short_handle: str
    state: ShortHandleState
    # Whom the domain names instead.
    points_to: str | None = None
    # The address on the domain where others ask, and what it has to answer there.
    url: str
    answer: dict[str, Any]
    # Where the domain can forward that request instead of answering itself. Null when this
    # instance would not name the person: it answers only for names that equal a username.
    forward_to: str | None = None


@dataclass(frozen=True, slots=True)
class ShortHandles:
    """Answers WebFinger, and helps people here to a working short handle."""

    session_factory: async_sessionmaker[AsyncSession]
    federation: FederationService

    async def person_at(self, resource: str) -> FederatedHandle | None:
        """Return whom an ``acct:`` address names here, for anybody who asks.

        None for everybody who may not be found, whatever the reason. A short handle counts
        only if its name is the username of the person who claims it. Otherwise the first
        one to claim a name would get it on every domain that forwards its requests here.
        """
        runtime, state = await self._active()
        # In the other mode only known instances may ask, and here nobody proves who it is.
        if runtime is None or state.mode is not FederationMode.OPEN:
            return None
        try:
            account = parse_account(resource)
        except InvalidIdentityError:
            return None
        # One statement for all of it, so that the reasons take the same time as well. That
        # includes a blocked domain, or the block list could be read from the time.
        found = exists().where(
            true() if state.active_toward(handle_origin(account)) else false(),
            User.username == account.username,
            User.is_active.is_(True),
            User.role != "system",
            User.federation_discoverable.is_(True),
        )
        authority = origin_authority(runtime.local.origin)
        if account.host != authority:
            found = found.where(User.short_handle == str(account))
        async with self.session_factory() as session:
            if not await session.scalar(select(found)):
                return None
        return FederatedHandle(account.username, authority)

    async def claim(self, value: str | None) -> str | None:
        """Return the stored form of the short handle that a person wants. None for no one.

        Raises :class:`FederationSharingError` for what cannot be a short handle. Whether it
        works is another question, because the domain can be set up later.
        """
        if value is None or not value.strip():
            return None
        runtime = await self._require_active()
        try:
            handle = parse_handle(value.strip())
        except InvalidIdentityError:
            raise FederationSharingError(
                422, "validation_error", "Write a short handle like @name@example.org."
            ) from None
        if handle_origin(handle) == runtime.local.origin:
            raise FederationSharingError(
                422,
                "validation_error",
                "A short handle is on another domain than this Cognis. Here you have your username.",
            )
        return str(handle)

    async def check(self, email: str) -> ShortHandleCheck | None:
        """Ask the domain of a person's short handle whether it names them. None without one.

        Hold no database session: this waits for the domain.
        """
        runtime = await self._require_active()
        state = await self.federation.policy.read()
        async with self.session_factory() as session:
            user = await get_active_user(session, email)
        if user is None or user.short_handle is None or user.username is None:
            return None
        handle = parse_handle(user.short_handle)
        person = FederatedHandle(user.username, origin_authority(runtime.local.origin))
        named = None
        result: ShortHandleState
        if not state.active_toward(handle_origin(handle)):
            result = "not_allowed"
        elif not user.federation_discoverable:
            result = "hidden"
        else:
            try:
                named = await ask_domain(runtime.client, handle)
            except FederationUnreachableError:
                result = "unreachable"
            else:
                result = (
                    "works" if named == person else "not_found" if named is None else "elsewhere"
                )
        answers_here = state.mode is FederationMode.OPEN and handle.username == person.username
        return ShortHandleCheck(
            short_handle=str(handle),
            state=result,
            points_to=str(named) if named is not None and named != person else None,
            url=f"{handle_origin(handle)}{webfinger_target(handle)}",
            answer=webfinger_answer(person),
            forward_to=f"{runtime.local.origin}{WEBFINGER_PATH}" if answers_here else None,
        )

    async def _active(self) -> tuple[FederationRuntime | None, FederationState]:
        state = await self.federation.policy.read()
        return self.federation.runtime if state.active else None, state

    async def _require_active(self) -> FederationRuntime:
        runtime, _ = await self._active()
        if runtime is None:
            raise FederationSharingError(
                409,
                "federation_inactive",
                "Short handles need federation with other Cognis instances, which is off here.",
            )
        return runtime
