"""People on other instances: what is remembered about them, and how they are found.

What is stored is for display and can be rebuilt (spec sections 7.1 and 13). All of it was
written by the other instance, so it is cleaned and shortened, and pictures are encoded
again, before they are kept.

Reading a profile tells the other instance that somebody here deals with that person. So a
profile is read for the first time only after somebody here decided something: searched
for the person, shared with them, or accepted or opened what came from them. Only then
does ``fetched_at`` have a value, and only then does anything read the profile again.

A profile can claim a short handle, ``@name@domain`` on another domain (spec section 4.4).
It is kept only while that domain names the person, and the domain is asked only when the
profile is read, so it learns no more than the person's instance does.
"""

from __future__ import annotations

import asyncio
import uuid
from collections import defaultdict
from collections.abc import AsyncIterator, Awaitable, Callable, Collection, Iterable
from contextlib import asynccontextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal, cast

from pydantic import BaseModel
from sqlalchemy import ColumnElement, Table, and_, delete, exists, func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.a2a_policy import A2ABindingError, a2a_principal_id
from cognis.core.federation.events import (
    MAX_PROFILE_BYTES,
    PROFILES_PATH,
    FederatedProfile,
)
from cognis.core.federation.foreign_work import foreign_work
from cognis.core.federation.identity import (
    FederatedHandle,
    InstanceOrigin,
    InvalidIdentityError,
    handle_origin,
    origin_authority,
    parse_handle,
)
from cognis.core.federation.instances import (
    as_utc,
    dialect_insert,
    ensure_instance,
    unreferenced,
    utc_now,
)
from cognis.core.federation.intake import RemoteChange
from cognis.core.federation.policy import FederationState
from cognis.core.federation.profiles import AVATAR_SIZE, channel_is_shared
from cognis.core.federation.service import FederationService
from cognis.core.federation.text import MAX_BIO_LENGTH, MAX_NAME_LENGTH, clean_line
from cognis.core.federation.tokens import INSTANCE_SUBJECT
from cognis.core.federation.transport import FederationHttpClient, FederationUnreachableError
from cognis.core.federation.webfinger import ask_domain
from cognis.core.federation.wire import load_json_object
from cognis.core.image_variants import avatar_image_url, reencode
from cognis.logging import get_logger
from cognis.store.federation_models import (
    FederatedPrincipalRow,
    FederationDirectoryEntryRow,
    FederationGrantRow,
    FederationInboundItemRow,
    FederationInstanceRow,
)
from cognis.store.models import AppChannelDeliveryRow, Conversation, ManagedChannelBinding, User

logger = get_logger(__name__)

MAX_AVATAR_BYTES = 2 * 1024 * 1024
_MAX_QUERY_LENGTH = 400
_REFRESH_AFTER = timedelta(days=1)
# How long a short handle is shown after its domain confirmed it. It is confirmed again
# before that, with some attempts in case the domain does not answer.
_SHORT_HANDLE_LIFETIME = timedelta(days=1)
_SHORT_HANDLE_REFRESH_AFTER = timedelta(hours=20)
_SHORT_HANDLE_RETRY_AFTER = timedelta(minutes=30)
# How long the copy of another instance's directory is used after it was read.
DIRECTORY_LIFETIME = timedelta(days=1)
_FORGOTTEN_AFTER = timedelta(days=30)
_REFRESH_BATCH = 500
_REFRESH_INSTANCES = 8
_REMOVAL_BATCH = 500
_PRINCIPALS = cast(Table, FederatedPrincipalRow.__table__)


Lookup = Literal["found", "not_found", "unreachable"]


class RemotePerson(BaseModel):
    """A person on another instance, for people and agents here.

    ``target_ref`` names the person in calls that share something. ``instance`` is their
    host, to be shown with the name, because the name is the other side's own choice.
    """

    target_ref: str
    handle: str
    display_name: str
    instance: str
    # ``@name@domain`` on a domain of the person's own, which confirmed it. For display with
    # the instance, never instead of it.
    short_handle: str | None = None
    bio: str | None = None
    avatar_url: str | None = None


class PeopleResult(BaseModel):
    """Remote people that match, and how asking their instance went."""

    people: list[RemotePerson]
    # Null when no instance was asked, because the query was not a complete handle.
    lookup: Lookup | None = None
    # Set when the query is the short handle of somebody here, who is no remote person.
    local_username: str | None = None


NOBODY = PeopleResult(people=[])


@dataclass(frozen=True, slots=True)
class _Known:
    """What is stored about a person whose profile is read again."""

    origin: InstanceOrigin
    username: str
    profile_version: int
    avatar_image_id: str | None


@dataclass(frozen=True, slots=True)
class _ShortHandle:
    """A short handle that a profile claims, and what its domain said about it.

    Without both times the domain did not answer. An earlier confirmation then counts until
    it expires.
    """

    handle: FederatedHandle
    # When the domain was asked and named the person, or when it was found not to be theirs.
    confirmed_at: datetime | None = None
    refused_at: datetime | None = None


def to_person(principal: FederatedPrincipalRow, origin: str) -> RemotePerson:
    """Describe a stored person. ``origin`` is the one of their instance."""
    authority = origin_authority(InstanceOrigin(origin))
    confirmed_at = principal.short_handle_checked_at
    is_confirmed = (
        confirmed_at is not None and as_utc(confirmed_at) > utc_now() - _SHORT_HANDLE_LIFETIME
    )
    return RemotePerson(
        target_ref=principal.principal_id,
        handle=str(FederatedHandle(principal.username, authority)),
        display_name=principal.display_name or principal.username,
        instance=authority,
        short_handle=principal.short_handle if is_confirmed else None,
        bio=principal.bio,
        avatar_url=(
            avatar_image_url(principal.avatar_image_id) if principal.avatar_image_id else None
        ),
    )


async def remote_people(
    session: AsyncSession, principal_ids: Collection[str]
) -> dict[str, RemotePerson]:
    """Return the people on other instances that are still known, by their IDs here."""
    if not principal_ids:
        return {}
    rows = await session.execute(
        select(FederatedPrincipalRow, FederationInstanceRow.origin)
        .join(FederationInstanceRow)
        .where(FederatedPrincipalRow.principal_id.in_(principal_ids))
    )
    return {row.principal_id: to_person(row, origin) for row, origin in rows.tuples()}


async def remote_authors(
    session: AsyncSession, conversations: Iterable[Conversation]
) -> dict[str, RemotePerson]:
    """Return who on another instance wrote conversations with agents here, by conversation.

    They belong to the account of the agent's owner, who is not their author. All others are
    left out.
    """
    authors: dict[str, str] = {}
    for conversation in conversations:
        with suppress(A2ABindingError):
            if (principal_id := a2a_principal_id(conversation)) is not None:
                authors[conversation.conversation_id] = principal_id
    people = await remote_people(session, set(authors.values()))
    return {
        conversation_id: people[principal_id]
        for conversation_id, principal_id in authors.items()
        if principal_id in people
    }


async def remember_person(
    session: AsyncSession, instance_id: str, username: str, *, name: str = "", used: bool = True
) -> FederatedPrincipalRow:
    """Return the row of a person on a known instance, locked, and create it if needed.

    Runs in the caller's transaction and never commits. ``name`` is shown until the
    profile is read. The lock keeps the row until something refers to it. ``used`` is
    False when nobody here did anything with the person, so that they can be forgotten.
    """
    now = utc_now()
    name = clean_line(name, MAX_NAME_LENGTH)
    # Always an update, because only that locks an existing row.
    values: dict[str, Any] = {"last_used_at": now if used else FederatedPrincipalRow.last_used_at}
    if name:
        values["display_name"] = func.coalesce(FederatedPrincipalRow.display_name, name)
    principal_id = await session.scalar(
        dialect_insert(session, FederatedPrincipalRow)
        .values(
            principal_id=f"fpr_{uuid.uuid4().hex}",
            instance_id=instance_id,
            username=username,
            display_name=name or None,
            profile_version=0,
            last_used_at=now,
            created_at=now,
        )
        .on_conflict_do_update(index_elements=["instance_id", "username"], set_=values)
        .returning(FederatedPrincipalRow.principal_id)
    )
    principal = await session.get(FederatedPrincipalRow, principal_id, populate_existing=True)
    assert principal is not None
    return principal


async def use_person(session: AsyncSession, principal_id: str) -> tuple[str, InstanceOrigin] | None:
    """Lock a stored person and their instance for a record that is about to refer to them.

    Returns the instance's ID and origin, or None when nobody has this ID. Never commits.
    """
    origin = await session.scalar(
        select(FederationInstanceRow.origin)
        .join(FederatedPrincipalRow)
        .where(FederatedPrincipalRow.principal_id == principal_id)
    )
    if origin is None:
        return None
    instance_id = await ensure_instance(session, InstanceOrigin(origin))
    known = await session.scalar(
        update(FederatedPrincipalRow)
        .where(FederatedPrincipalRow.principal_id == principal_id)
        .values(last_used_at=utc_now())
        .returning(FederatedPrincipalRow.principal_id)
        .execution_options(synchronize_session=False)
    )
    return None if known is None else (instance_id, InstanceOrigin(origin))


# Who is found by a part of the name: people with whom somebody here has something in common.
# Not somebody who was only looked for or blocked, and not the sender of an item that
# nobody accepted, who could otherwise put any name into everybody's searches.
RELATIONS: tuple[Callable[[], ColumnElement[bool]], ...] = (
    lambda: exists().where(FederationGrantRow.principal_id == _PRINCIPALS.c.principal_id),
    lambda: exists().where(
        AppChannelDeliveryRow.recipient_principal_id == _PRINCIPALS.c.principal_id
    ),
    lambda: exists().where(
        FederationInboundItemRow.owner_principal_id == _PRINCIPALS.c.principal_id,
        or_(
            FederationInboundItemRow.status == "accepted",
            and_(
                FederationInboundItemRow.status.in_(("revoked", "ended")),
                FederationInboundItemRow.answered_at.is_not(None),
            ),
        ),
    ),
)


def _may_be_read() -> ColumnElement[bool]:
    """Match people whose profile is read without a new decision about them.

    It was read before, or somebody here shares something with them. The second is for
    people who were found in a directory, whose profile nobody had to read for that.
    """
    return or_(
        FederatedPrincipalRow.fetched_at.is_not(None),
        exists().where(
            FederationGrantRow.principal_id == FederatedPrincipalRow.principal_id,
            FederationGrantRow.status == "active",
        ),
    )


@asynccontextmanager
async def _asking_domain(
    client: FederationHttpClient, handle: FederatedHandle
) -> AsyncIterator[Awaitable[FederatedHandle | None]]:
    """Ask whom a handle's host names for it while the block asks it for the profile.

    One after the other, a host that is down would be waited for twice. An answer that the
    block does not need is dropped.
    """
    asking = asyncio.create_task(ask_domain(client, handle))
    try:
        yield asking
    finally:
        asking.cancel()
        await asyncio.gather(asking, return_exceptions=True)


class PeopleDirectory:
    """Finds people on other instances and keeps what is known about them current."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        federation: FederationService,
        artifact_store: Any,
    ) -> None:
        """Asks other instances only while federation is active toward them."""
        self._session_factory = session_factory
        self._federation = federation
        self._artifact_store = artifact_store

    # --- Search ---

    async def local_query(self, query: str) -> str:
        """Turn a handle of a person here into the ``@user`` that local searches know.

        That is their full handle, or a short handle that its domain confirms and that is
        not the handle of somebody on that domain. The latter asks the domain if somebody
        here claims it, so hold no database session.
        """
        runtime = self._federation.runtime
        if runtime is None or not query.strip().startswith("@"):
            return query
        try:
            handle = parse_handle(query.strip())
        except InvalidIdentityError:
            return query
        state = await self._federation.policy.read()
        if handle_origin(handle) == runtime.local.origin:
            return f"@{handle.username}" if state.active else query
        if not state.active_toward(handle_origin(handle)) or not await self._is_claimed(handle):
            return query
        async with _asking_domain(runtime.client, handle) as answer:
            if await self._ask_instance(handle) == "found" or await self._is_listed(state, handle):
                return query
            try:
                named = await answer
            except FederationUnreachableError:
                return query
        if named is None or not await self._is_claimed(handle, by=named):
            return query
        return f"@{named.username}"

    async def _is_claimed(
        self, handle: FederatedHandle, *, by: FederatedHandle | None = None
    ) -> bool:
        """Tell whether somebody here, or exactly this person, claims a short handle."""
        runtime = self._federation.runtime
        if by is not None and (runtime is None or handle_origin(by) != runtime.local.origin):
            return False
        claims = [
            User.short_handle == str(handle),
            User.is_active.is_(True),
            User.role != "system",
        ]
        if by is not None:
            claims.append(User.username == by.username)
        async with self._session_factory() as session:
            return bool(await session.scalar(select(exists().where(*claims))))

    async def search(self, query: str, *, limit: int = 20) -> PeopleResult:
        """Find remote people by exact handle, or by a part of their name.

        Local people are the caller's to find, with its own rules, and come first.
        ``user@host`` without a leading ``@`` is an email address as long as someone here
        has it, also a disabled account; only otherwise it is taken for a handle. An exact
        handle is looked up on its instance, or as a short handle through its domain. A part
        of a name finds the people already known, then those whom trusted instances list; no
        instance is asked for it. Hold no database session: this can wait for a network.
        """
        state = await self._federation.policy.read()
        runtime = self._federation.runtime
        query = clean_line(query, _MAX_QUERY_LENGTH)
        if not state.active or runtime is None:
            return NOBODY
        try:
            handle = parse_handle(query)
        except InvalidIdentityError:
            handle = None
        if handle is not None and not query.startswith("@") and await self._has_account(query):
            return NOBODY
        if handle is None and (len(query) < 3 or "@" in query):
            return NOBODY
        if handle is None:
            people = [
                to_person(principal, origin)
                for principal, origin in await self._known(query=query)
                if state.active_toward(InstanceOrigin(origin))
            ][:limit]
            return PeopleResult(
                people=people + await self._listed(state, query, limit=limit, known=people)
            )
        origin = handle_origin(handle)
        if origin == runtime.local.origin or not state.active_toward(origin):
            return NOBODY
        asked_at = utc_now()
        async with _asking_domain(runtime.client, handle) as answer:
            lookup = await self._ask_instance(handle)
            if lookup == "found" or await self._is_listed(state, handle):
                # The name belongs to somebody on that very instance, so it is nobody's short handle.
                await self._withdraw(handle, utc_now())
                return await self._found(handle, lookup, state)
            try:
                named = await answer
            except FederationUnreachableError:
                return await self._found(handle, "unreachable", state)
        await self._withdraw(handle, asked_at, except_for=named)
        # A domain that names somebody of its own was just asked for them.
        if named is not None and named.host != handle.host:
            return await self._look_up_named(named, _ShortHandle(handle, asked_at), state)
        return await self._found(handle, lookup, state)

    async def _look_up_named(
        self, person: FederatedHandle, via: _ShortHandle, state: FederationState
    ) -> PeopleResult:
        """Look up the person whom the domain of a short handle names."""
        runtime = self._federation.runtime
        assert runtime is not None
        if handle_origin(person) == runtime.local.origin:
            if not await self._is_claimed(via.handle, by=person):
                return PeopleResult(people=[], lookup="not_found")
            return PeopleResult(people=[], lookup="found", local_username=person.username)
        if not state.active_toward(handle_origin(person)):
            return NOBODY
        lookup = await self._ask_instance(person, via=via)
        # Whoever did not claim the short handle is not the one who was searched for.
        return await self._found(person if lookup == "found" else via.handle, lookup, state)

    async def _ask_instance(
        self, handle: FederatedHandle, *, via: _ShortHandle | None = None
    ) -> Lookup:
        try:
            return "found" if await self.look_up(handle, via=via) else "not_found"
        except FederationUnreachableError:
            return "unreachable"

    async def _found(
        self, handle: FederatedHandle, lookup: Lookup, state: FederationState
    ) -> PeopleResult:
        """Return what is known about an exact handle after everybody was asked."""
        known = await self._known(handle=handle, related=lookup != "found")
        people = [to_person(*row) for row in known if state.active_toward(InstanceOrigin(row[1]))]
        if lookup != "found":
            # Who is listed need not be found by exact handle. Their instance still told us.
            listed = await self._listed(state, handle=handle, limit=1)
            if listed and lookup == "not_found":
                lookup = "found"
            people = people or listed
        return PeopleResult(people=people, lookup=lookup)

    async def _has_account(self, email: str) -> bool:
        async with self._session_factory() as session:
            return bool(
                await session.scalar(
                    select(exists().where(func.lower(User.email) == email.lower()))
                )
            )

    async def _known(
        self, *, query: str = "", handle: FederatedHandle | None = None, related: bool = True
    ) -> list[tuple[FederatedPrincipalRow, str]]:
        statement = select(FederatedPrincipalRow, FederationInstanceRow.origin).join(
            FederationInstanceRow
        )
        if handle is not None:
            matches: ColumnElement[bool] = and_(
                FederatedPrincipalRow.username == handle.username,
                FederationInstanceRow.origin == handle_origin(handle),
            )
            if related:
                # Its domain could not be asked just now, or it would have lost the name.
                matches = or_(
                    matches,
                    and_(
                        FederatedPrincipalRow.short_handle == str(handle),
                        FederatedPrincipalRow.short_handle_checked_at
                        > utc_now() - _SHORT_HANDLE_LIFETIME,
                    ),
                )
            statement = statement.where(matches)
        else:
            statement = statement.where(
                func.lower(FederatedPrincipalRow.display_name).contains(
                    query.lower(), autoescape=True
                )
            )
        if related:
            statement = statement.where(or_(*(relation() for relation in RELATIONS)))
        async with self._session_factory() as session:
            rows = await session.execute(
                statement.order_by(FederatedPrincipalRow.principal_id).limit(200)
            )
            return [(principal, origin) for principal, origin in rows.tuples()]

    async def _listed(
        self,
        state: FederationState,
        query: str = "",
        *,
        handle: FederatedHandle | None = None,
        limit: int,
        known: Collection[RemotePerson] = (),
    ) -> list[RemotePerson]:
        """Find people in the copies of the directories that trusted instances share.

        Fills up to ``limit`` people together with ``known``, who come first. Whoever is
        found gets a row, because sharing needs one. It causes no request, and without a use
        it is forgotten after a day, like the entry itself.
        """
        origins = [origin for origin in state.trusted if state.shares_directory_with(origin)]
        if len(known) >= limit or not origins:
            return []
        entry, person = FederationDirectoryEntryRow, FederatedPrincipalRow
        statement = (
            select(entry, FederationInstanceRow.origin, person)
            .join(FederationInstanceRow, FederationInstanceRow.instance_id == entry.instance_id)
            .outerjoin(
                person,
                and_(person.instance_id == entry.instance_id, person.username == entry.username),
            )
            .where(
                FederationInstanceRow.origin.in_(origins),
                FederationInstanceRow.directory_read_at > utc_now() - DIRECTORY_LIFETIME,
            )
        )
        if handle is not None:
            statement = statement.where(
                entry.username == handle.username,
                FederationInstanceRow.origin == handle_origin(handle),
            )
        else:
            statement = statement.where(
                or_(
                    func.lower(entry.display_name).contains(query.lower(), autoescape=True),
                    entry.username.contains(query.lower(), autoescape=True),
                ),
                or_(
                    person.principal_id.is_(None),
                    person.principal_id.not_in([other.target_ref for other in known]),
                ),
            )
        async with self._session_factory() as session:
            found = (
                (
                    await session.execute(
                        statement.order_by(
                            func.lower(entry.display_name), entry.username, entry.instance_id
                        ).limit(limit - len(known))
                    )
                )
                .tuples()
                .all()
            )
            rows = {
                (listed.instance_id, listed.username): principal for listed, _, principal in found
            }
            # A profile that was read before stays as unused as it was, or this search would
            # keep it current with requests. In one order, so that two searches cannot wait
            # for each other.
            for listed in sorted(
                (
                    listed
                    for listed, _, principal in found
                    if principal is None or principal.fetched_at is None
                ),
                key=lambda listed: (listed.instance_id, listed.username),
            ):
                rows[listed.instance_id, listed.username] = await remember_person(
                    session,
                    listed.instance_id,
                    listed.username,
                    name=listed.display_name,
                )
            await session.commit()
        return [
            to_person(rows[listed.instance_id, listed.username], origin).model_copy(
                update={"display_name": listed.display_name, "bio": listed.bio}
            )
            for listed, origin, _ in found
        ]

    async def _is_listed(self, state: FederationState, handle: FederatedHandle) -> bool:
        """Tell whether the instance in a handle lists this person in its directory."""
        origin = handle_origin(handle)
        if not state.shares_directory_with(origin):
            return False
        entry, instance = FederationDirectoryEntryRow, FederationInstanceRow
        listed = exists().where(
            entry.username == handle.username,
            entry.instance_id == instance.instance_id,
            instance.origin == origin,
            instance.directory_read_at > utc_now() - DIRECTORY_LIFETIME,
        )
        async with self._session_factory() as session:
            return bool(await session.scalar(select(listed)))

    async def person(self, principal_id: str) -> RemotePerson | None:
        """Return one stored person by their ``target_ref``."""
        async with self._session_factory() as session:
            row = (
                await session.execute(
                    select(FederatedPrincipalRow, FederationInstanceRow.origin)
                    .join(FederationInstanceRow)
                    .where(FederatedPrincipalRow.principal_id == principal_id)
                )
            ).one_or_none()
        return None if row is None else to_person(row[0], row[1])

    # --- Profiles ---

    async def look_up(self, handle: FederatedHandle, *, via: _ShortHandle | None = None) -> bool:
        """Ask a person's instance for their profile and store it. False if it knows nobody.

        With ``via``, whose domain just named this person, also False and nothing stored if
        their profile does not claim that short handle. Raises
        :class:`FederationUnreachableError`. The caller checked that federation is active
        toward the instance.
        """
        origin = handle_origin(handle)
        async with self._session_factory() as session:
            stored = await session.scalar(
                select(FederatedPrincipalRow)
                .join(FederationInstanceRow)
                .where(
                    FederationInstanceRow.origin == origin,
                    FederatedPrincipalRow.username == handle.username,
                )
            )
        return await self._read_profile(
            _Known(
                origin,
                handle.username,
                stored.profile_version if stored else 0,
                stored.avatar_image_id if stored else None,
            ),
            used=True,
            via=via,
        )

    async def meet(self, principal_id: str) -> None:
        """Read a person's profile if that never happened, after a decision about them.

        Only for display, so an instance that cannot be reached changes nothing.
        """
        async with self._session_factory() as session:
            row = (
                await session.execute(
                    select(FederatedPrincipalRow, FederationInstanceRow.origin)
                    .join(FederationInstanceRow)
                    .where(
                        FederatedPrincipalRow.principal_id == principal_id,
                        FederatedPrincipalRow.fetched_at.is_(None),
                    )
                )
            ).one_or_none()
        if row is None:
            return
        principal, origin = row[0], InstanceOrigin(row[1])
        if not await self._federation.policy.is_active_toward(origin):
            return
        try:
            await self._read_profile(_Known(origin, principal.username, 0, None), used=True)
        except FederationUnreachableError:
            return

    async def apply(self, change: RemoteChange) -> None:
        """Read a profile again because its instance announced a new version.

        The request shows that somebody here knows the person, so it is sent only when that
        is known there already, and never because something merely arrived from them.
        """
        async with self._session_factory() as session:
            principal = await session.scalar(
                select(FederatedPrincipalRow).where(
                    FederatedPrincipalRow.instance_id == change.instance_id,
                    FederatedPrincipalRow.username == change.resource_id,
                    _may_be_read(),
                    FederatedPrincipalRow.profile_version < change.version,
                )
            )
        if principal is not None:
            await self._read_profile(
                _Known(
                    change.origin,
                    principal.username,
                    principal.profile_version,
                    principal.avatar_image_id,
                )
            )

    async def refresh_due(self) -> int:
        """Read profiles again that are a day old and were used in the last 30 days.

        Covers lost events. One whose short handle is about to expire has its turn earlier.
        Returns how many were read.
        """
        state = await self._federation.policy.read()
        if not state.active:
            return 0
        now = utc_now()
        is_due = (
            _may_be_read(),
            or_(
                FederatedPrincipalRow.fetched_at.is_(None),
                FederatedPrincipalRow.fetched_at < now - _REFRESH_AFTER,
                and_(
                    FederatedPrincipalRow.short_handle.is_not(None),
                    FederatedPrincipalRow.short_handle_checked_at.between(
                        now - _SHORT_HANDLE_LIFETIME, now - _SHORT_HANDLE_REFRESH_AFTER
                    ),
                    FederatedPrincipalRow.fetched_at < now - _SHORT_HANDLE_RETRY_AFTER,
                ),
            ),
            FederatedPrincipalRow.last_used_at > now - _FORGOTTEN_AFTER,
        )
        due: dict[InstanceOrigin, list[_Known]] = defaultdict(list)
        async with self._session_factory() as session:
            origins = await session.scalars(
                select(FederationInstanceRow.origin)
                .join(FederatedPrincipalRow)
                .where(*is_due)
                .distinct()
            )
            # Chosen before the limit, or people of blocked instances could fill it.
            active = [value for value in origins if state.active_toward(InstanceOrigin(value))]
            rows = await session.execute(
                select(FederatedPrincipalRow, FederationInstanceRow.origin)
                .join(FederationInstanceRow)
                .where(*is_due, FederationInstanceRow.origin.in_(active))
                .order_by(FederatedPrincipalRow.fetched_at.nulls_first())
                .limit(_REFRESH_BATCH)
            )
            for principal, value in rows.tuples():
                due[InstanceOrigin(value)].append(
                    _Known(
                        InstanceOrigin(value),
                        principal.username,
                        principal.profile_version,
                        principal.avatar_image_id,
                    )
                )
        places = asyncio.Semaphore(_REFRESH_INSTANCES)

        async def refresh(people: list[_Known]) -> int:
            async with places:
                for read, person in enumerate(people):
                    try:
                        await self._read_profile(person)
                    except FederationUnreachableError:
                        # The others there would wait for the same instance. All of them
                        # have their next turn tomorrow, so they cannot hold up others.
                        await self._asked(person.origin, [late.username for late in people[read:]])
                        return read
            return len(people)

        return sum(await asyncio.gather(*(refresh(people) for people in due.values())))

    async def _read_profile(
        self, known: _Known, *, used: bool = False, via: _ShortHandle | None = None
    ) -> bool:
        client = self._client()
        target = f"{PROFILES_PATH}/{known.username}"
        answer = await client.request(
            known.origin,
            "GET",
            target,
            subject=INSTANCE_SUBJECT,
            headers={"Accept": "application/json"},
            max_response_bytes=MAX_PROFILE_BYTES,
        )
        if answer.status == 404:
            # The person is gone, or does not want to be found any more. What is known
            # stays, because it labels what they shared, except for the short handle, which
            # their instance does not confirm any more.
            await self._asked(known.origin, [known.username], refused=True)
            return False
        if answer.status != 200:
            raise FederationUnreachableError
        try:
            profile = FederatedProfile.model_validate(load_json_object(answer.body))
            named = parse_handle(profile.handle)
        except ValueError:
            raise FederationUnreachableError from None
        if named != FederatedHandle(known.username, origin_authority(known.origin)):
            raise FederationUnreachableError
        claimed = self._claimed_short_handle(profile, known.origin)
        if via is not None and via.handle != claimed:
            assert via.confirmed_at is not None
            await self._withdraw(via.handle, via.confirmed_at)
            return False
        short_handle = via or await self._ask_about(claimed, named)

        avatar_image_id = known.avatar_image_id if profile.avatar else None
        fetched_avatar = None
        if profile.avatar and (avatar_image_id is None or profile.version != known.profile_version):
            avatar_image_id = fetched_avatar = await self._copy_avatar(known)
        await self._store(known, profile, avatar_image_id, fetched_avatar, short_handle, used=used)
        if short_handle is not None and short_handle.confirmed_at is not None:
            await self._name(known, profile.version, short_handle.handle, short_handle.confirmed_at)
        return True

    # --- Short handles ---

    def _claimed_short_handle(
        self, profile: FederatedProfile, origin: InstanceOrigin
    ) -> FederatedHandle | None:
        """Return the short handle that a profile claims, if it can be one."""
        if profile.short_handle is None:
            return None
        try:
            claimed = parse_handle(profile.short_handle)
        except InvalidIdentityError:
            return None
        runtime = self._federation.runtime
        # Both instances have their own people under such names.
        if runtime is None or handle_origin(claimed) in (origin, runtime.local.origin):
            return None
        return claimed

    async def _ask_about(
        self, claimed: FederatedHandle | None, person: FederatedHandle
    ) -> _ShortHandle | None:
        """Find out whether a claimed short handle is the person's. None without a claim."""
        if claimed is None:
            return None
        asked_at = utc_now()
        state = await self._federation.policy.read()
        if not state.active_toward(handle_origin(claimed)):
            return _ShortHandle(claimed, refused_at=asked_at)
        if await self._is_listed(state, claimed):
            # It is the handle of somebody on that domain.
            return _ShortHandle(claimed, refused_at=asked_at)
        # Not the time from above: the domain answers for now, not for when the checks began.
        asked_at = utc_now()
        try:
            named = await ask_domain(self._client(), claimed)
        except FederationUnreachableError:
            return _ShortHandle(claimed)
        if named != person:
            return _ShortHandle(claimed, refused_at=asked_at)
        return _ShortHandle(claimed, confirmed_at=asked_at)

    @staticmethod
    def _keep_or_drop(principal: FederatedPrincipalRow, answer: _ShortHandle | None) -> None:
        """Drop a stored short handle that the profile or its domain does not confirm."""
        if answer is None:
            principal.short_handle = None
            principal.short_handle_checked_at = utc_now()
            return
        if principal.short_handle != str(answer.handle):
            principal.short_handle = None
        checked_at = principal.short_handle_checked_at
        if answer.refused_at is not None and (
            checked_at is None or as_utc(checked_at) <= answer.refused_at
        ):
            principal.short_handle = None
            principal.short_handle_checked_at = answer.refused_at

    async def _name(
        self,
        person: _Known,
        profile_version: int,
        short_handle: FederatedHandle,
        confirmed_at: datetime,
    ) -> None:
        """Keep a confirmed short handle, and take it from whoever had it before.

        An older answer never wins over a newer one. Whoever was confirmed later than this
        keeps the name, because the unique index then refuses it to this person. And a
        withdrawal leaves its time, so that a confirmation from before it changes nothing.
        """
        row, name = FederatedPrincipalRow, str(short_handle)
        is_person = and_(
            row.username == person.username,
            row.instance_id.in_(
                select(FederationInstanceRow.instance_id).where(
                    FederationInstanceRow.origin == person.origin
                )
            ),
        )
        async with self._session_factory() as session:
            # Both rows in one order, so that two such changes cannot wait for each other.
            await session.execute(
                select(row.principal_id)
                .where(or_(row.short_handle == name, is_person))
                .order_by(row.principal_id)
                .with_for_update()
            )
            await session.execute(
                update(row)
                .where(
                    row.short_handle == name,
                    ~is_person,
                    row.short_handle_checked_at <= confirmed_at,
                )
                .values(short_handle=None, short_handle_checked_at=confirmed_at)
                .execution_options(synchronize_session=False)
            )
            try:
                await session.execute(
                    update(row)
                    # Not if a newer profile was read meanwhile, or this one forgotten.
                    .where(
                        is_person,
                        row.profile_version == profile_version,
                        or_(
                            row.short_handle_checked_at.is_(None),
                            row.short_handle_checked_at <= confirmed_at,
                        ),
                    )
                    .values(short_handle=name, short_handle_checked_at=confirmed_at)
                    .execution_options(synchronize_session=False)
                )
                await session.commit()
            except IntegrityError:
                # Its domain named somebody else later or at the same moment.
                await session.rollback()

    async def _withdraw(
        self,
        short_handle: FederatedHandle,
        asked_at: datetime,
        *,
        except_for: FederatedHandle | None = None,
    ) -> None:
        """Take a short handle from everybody whom its domain did not name at this time."""
        row = FederatedPrincipalRow
        had_it: list[ColumnElement[bool]] = [
            row.short_handle == str(short_handle),
            row.short_handle_checked_at <= asked_at,
        ]
        if except_for is not None:
            had_it.append(
                or_(
                    row.username != except_for.username,
                    row.instance_id.not_in(
                        select(FederationInstanceRow.instance_id).where(
                            FederationInstanceRow.origin == handle_origin(except_for)
                        )
                    ),
                )
            )
        async with self._session_factory() as session:
            await session.execute(
                update(row)
                .where(*had_it)
                .values(short_handle=None, short_handle_checked_at=asked_at)
                .execution_options(synchronize_session=False)
            )
            await session.commit()

    async def _copy_avatar(self, known: _Known) -> str | None:
        """Store our own copy of a person's avatar. None if there is no usable one."""
        try:
            answer = await self._client().request(
                known.origin,
                "GET",
                f"{PROFILES_PATH}/{known.username}/avatar",
                subject=INSTANCE_SUBJECT,
                headers={"Accept": "image/webp"},
                max_response_bytes=MAX_AVATAR_BYTES,
            )
        except FederationUnreachableError:
            return None  # The profile is of use without it, and a later read tries again.
        if answer.status != 200 or self._artifact_store is None:
            return None
        # Whatever the other side calls the bytes, only what decodes as an image is kept. Not in
        # the places for images of this instance, which one origin could fill.
        copy = await foreign_work(
            INSTANCE_SUBJECT, known.origin, reencode, answer.body, (AVATAR_SIZE, AVATAR_SIZE)
        )
        if copy is None:
            return None
        image_id = str(self._artifact_store.generate_id("img"))
        # Without an owner: every signed-in person may see it, like other avatars.
        await self._artifact_store.async_save("avatars", image_id, "image", copy, "image/webp")
        return image_id

    async def _store(
        self,
        known: _Known,
        profile: FederatedProfile,
        avatar_image_id: str | None,
        fetched_avatar: str | None,
        short_handle: _ShortHandle | None,
        *,
        used: bool,
    ) -> None:
        async with self._session_factory() as session:
            instance_id = await ensure_instance(session, known.origin)
            principal: FederatedPrincipalRow | None
            if used:
                principal = await remember_person(session, instance_id, known.username)
            else:
                # Nobody here asked for this. A profile that was forgotten meanwhile stays so.
                principal = await session.scalar(
                    select(FederatedPrincipalRow)
                    .where(
                        FederatedPrincipalRow.instance_id == instance_id,
                        FederatedPrincipalRow.username == known.username,
                        _may_be_read(),
                    )
                    .with_for_update()
                )
            if principal is None:
                await session.rollback()
                await self._delete_avatars([fetched_avatar])
                return
            before = principal.avatar_image_id
            # Somebody else may have read a newer version meanwhile.
            newest = profile.version >= principal.profile_version
            if newest:
                principal.display_name = (
                    clean_line(profile.display_name, MAX_NAME_LENGTH) or known.username
                )
                principal.bio = clean_line(profile.bio or "", MAX_BIO_LENGTH) or None
                principal.avatar_image_id = avatar_image_id
                principal.profile_version = profile.version
                self._keep_or_drop(principal, short_handle)
            principal.fetched_at = utc_now()
            await session.commit()
        unused = before if newest and before != avatar_image_id else None
        if not newest:
            unused = fetched_avatar
        await self._delete_avatars([unused])

    async def _asked(
        self, origin: InstanceOrigin, usernames: Collection[str], *, refused: bool = False
    ) -> None:
        """Remember that known profiles were asked for, though there was no answer to keep.

        One that was never read stays so, unless something is shared with the person: its row
        may exist only because something waits here, and nothing that is asked later may
        depend on that.
        """
        now = utc_now()
        values: dict[str, Any] = {"fetched_at": now}
        if refused:
            values |= {"short_handle": None, "short_handle_checked_at": now}
        async with self._session_factory() as session:
            await session.execute(
                update(FederatedPrincipalRow)
                .where(
                    FederatedPrincipalRow.username.in_(usernames),
                    _may_be_read(),
                    FederatedPrincipalRow.instance_id.in_(
                        select(FederationInstanceRow.instance_id).where(
                            FederationInstanceRow.origin == origin
                        )
                    ),
                )
                .values(**values)
                .execution_options(synchronize_session=False)
            )
            await session.commit()

    def _client(self) -> Any:
        runtime = self._federation.runtime
        if runtime is None:
            raise FederationUnreachableError
        return runtime.client

    # --- Retention ---

    async def forget(self) -> int:
        """Forget everybody with whom nobody dealt for long enough. Returns how many."""
        forgotten = 0
        while batch := await self._forget_batch():
            forgotten += batch
        return forgotten

    async def _forget_batch(self) -> int:
        """Forget the profiles of some people with whom nobody dealt for 30 days.

        The row goes too, unless something refers to it. Then it keeps only the name, as if
        the profile had never been read. Otherwise a share that waits unanswered, which
        keeps the row, would change what is asked of the other instance later, and so tell
        it that the share arrived.

        Whoever was only found in a directory goes after a day, or their name would stay here
        long after they left the directory.
        """
        person = FederatedPrincipalRow
        now = utc_now()
        forgotten = (
            or_(
                person.last_used_at < now - _FORGOTTEN_AFTER,
                and_(person.fetched_at.is_(None), person.last_used_at < now - DIRECTORY_LIFETIME),
            ),
            ~exists().where(
                FederationGrantRow.principal_id == person.principal_id,
                FederationGrantRow.status == "active",
            ),
            ~exists().where(
                AppChannelDeliveryRow.recipient_principal_id == person.principal_id,
                AppChannelDeliveryRow.binding_id == ManagedChannelBinding.binding_id,
                channel_is_shared(),
            ),
            ~exists().where(
                FederationInboundItemRow.owner_principal_id == person.principal_id,
                FederationInboundItemRow.status == "accepted",
                FederationInboundItemRow.answered_at.is_not(None),
            ),
        )
        unused = unreferenced(_PRINCIPALS.c.principal_id)
        async with self._session_factory() as session:
            # The lock keeps new references out, and the changes look again for those that
            # were committed before it was granted.
            batch = (
                await session.execute(
                    select(person.principal_id, person.avatar_image_id)
                    .where(*forgotten, or_(person.fetched_at.is_not(None), and_(*unused)))
                    .limit(_REMOVAL_BATCH)
                    .with_for_update(skip_locked=True)
                )
            ).tuples()
            avatars = dict(batch.all())
            chosen = person.principal_id.in_(avatars)
            changed = {
                *await session.scalars(
                    delete(person)
                    .where(chosen, *forgotten, *unused)
                    .returning(person.principal_id)
                    .execution_options(synchronize_session=False)
                ),
                *await session.scalars(
                    update(person)
                    .where(chosen, *forgotten)
                    .values(
                        fetched_at=None,
                        profile_version=0,
                        bio=None,
                        avatar_image_id=None,
                        short_handle=None,
                        short_handle_checked_at=None,
                    )
                    .returning(person.principal_id)
                    .execution_options(synchronize_session=False)
                ),
            }
            await session.commit()
        await self._delete_avatars(avatars[principal_id] for principal_id in changed)
        return len(changed)

    async def _delete_avatars(self, image_ids: Iterable[str | None]) -> None:
        for image_id in image_ids:
            if image_id is not None and self._artifact_store is not None:
                await self._artifact_store.async_delete_object("avatars", image_id)
