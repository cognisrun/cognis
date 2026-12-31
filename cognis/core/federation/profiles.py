"""What other instances get to know about people here (spec sections 4.3 and 13)."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from contextlib import suppress
from dataclasses import dataclass
from typing import Any

from sqlalchemy import ColumnElement, Select, and_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.avatar_access import get_current_avatar_reference
from cognis.core.federation.events import (
    DIRECTORY_PAGE_SIZE,
    DirectoryPage,
    EventKind,
    FederatedProfile,
    ResourceType,
)
from cognis.core.federation.identity import (
    USERNAME_FORMAT,
    FederatedHandle,
    InstanceOrigin,
    origin_authority,
)
from cognis.core.federation.instances import utc_now
from cognis.core.federation.outbox import OutboundEvent, enqueue_events
from cognis.core.federation.service import FederationService
from cognis.core.federation.text import MAX_BIO_LENGTH, MAX_NAME_LENGTH, clean_line
from cognis.core.image_variants import reencoded_image
from cognis.store.federation_models import (
    FederatedPrincipalRow,
    FederationGrantRow,
    FederationInboundItemRow,
)
from cognis.store.models import AppChannelDeliveryRow, ManagedChannelBinding, User
from cognis.store.usernames import lock_username

AVATAR_SIZE = 512


def public_name(user: User) -> str:
    """Return what other instances call a local person."""
    return clean_line(user.name or "", MAX_NAME_LENGTH) or user.username or ""


async def public_accounts(
    session: AsyncSession, emails: Iterable[str], origin: InstanceOrigin | None
) -> dict[str, tuple[str, str]]:
    """Return the name and handle that these accounts have for other instances, by email.

    Accounts that other instances do not know, such as disabled ones, are left out. Without the
    ``origin`` of this instance there are no handles.
    """
    rows = await session.scalars(
        select(User).where(
            User.email.in_(set(emails)), User.is_active.is_(True), User.username.is_not(None)
        )
    )
    authority = None if origin is None else origin_authority(origin)
    return {
        user.email: (
            public_name(user),
            str(FederatedHandle(user.username, authority)) if authority else "",
        )
        for user in rows
        if user.username
    }


def _describe(user: User, origin: InstanceOrigin) -> FederatedProfile:
    authority = origin_authority(origin)
    assert user.username is not None
    # It is a claim, which whoever reads it has to check. One on this very instance could
    # only come from a time when it had another address, and would name somebody else.
    claim = user.short_handle
    if claim is not None and claim.endswith(f"@{authority}"):
        claim = None
    return FederatedProfile(
        handle=str(FederatedHandle(user.username, authority)),
        display_name=public_name(user),
        bio=clean_line(user.bio or "", MAX_BIO_LENGTH) or None,
        avatar=user.avatar_image_id is not None,
        short_handle=claim,
        version=user.profile_version,
    )


def channel_is_shared() -> ColumnElement[bool]:
    """Match the chats that a person on another instance can still read."""
    return and_(
        ManagedChannelBinding.federation_ended_at.is_(None),
        ManagedChannelBinding.expires_at > utc_now(),
    )


# The instances that may be told about a change of a person's profile, one query for each
# way to be known: the person owns a grant for someone there, has a chat with someone there,
# or answered something from there. An instance whose item still waits unanswered must not
# hear from this person, or it would learn that they exist (spec section 8.4).
KNOWN_BY: tuple[Callable[[str], Select[tuple[str]]], ...] = (
    lambda email: (
        select(FederatedPrincipalRow.instance_id)
        .join(FederationGrantRow)
        .where(FederationGrantRow.owner_email == email, FederationGrantRow.status == "active")
    ),
    lambda email: (
        select(FederatedPrincipalRow.instance_id)
        .join(AppChannelDeliveryRow)
        .join(ManagedChannelBinding)
        .where(ManagedChannelBinding.user_email == email, channel_is_shared())
    ),
    lambda email: select(FederationInboundItemRow.instance_id).where(
        FederationInboundItemRow.recipient_email == email,
        FederationInboundItemRow.status == "accepted",
        FederationInboundItemRow.answered_at.is_not(None),
    ),
)


async def announce_profile(session: AsyncSession, user: User) -> None:
    """Tell the instances that know this person that the profile has a new version.

    Call it under the account's row lock, after raising ``profile_version``. Never commits.
    """
    # The first use in federation fixes the username, so nobody elsewhere knows the others.
    if user.username_locked_at is None or user.username is None:
        return
    instances: set[str] = set()
    for known_by in KNOWN_BY:
        instances.update(await session.scalars(known_by(user.email)))
    await enqueue_events(
        session,
        [
            OutboundEvent(
                instance_id=instance_id,
                kind=EventKind.PROFILE_UPDATED,
                resource_type=ResourceType.PROFILE,
                resource_id=user.username,
                recipient=None,
                version=user.profile_version,
            )
            for instance_id in instances
        ],
    )


@dataclass(frozen=True, slots=True)
class LocalProfiles:
    """Serves profiles of local people to other instances.

    Callers answer the same for None, whatever its reason: the person does not exist, is
    disabled, or does not want to be found.
    """

    session_factory: async_sessionmaker[AsyncSession]
    federation: FederationService
    artifact_store: Any

    async def _person(self, session: AsyncSession, username: str) -> User | None:
        if USERNAME_FORMAT.fullmatch(username) is None:
            return None
        # One statement for all of it, so that the reasons take the same time as well.
        user = await session.scalar(
            select(User).where(
                User.username == username,
                User.is_active.is_(True),
                User.role != "system",
                User.federation_discoverable.is_(True),
            )
        )
        if user is None or user.username_locked_at is not None:
            return user
        # From now on somebody elsewhere may use this name for this person.
        if await lock_username(session, user.email) != username:
            return None
        await session.commit()
        return user

    async def read(self, username: str) -> FederatedProfile | None:
        """Return a discoverable person's profile."""
        runtime = self.federation.runtime
        async with self.session_factory() as session:
            user = await self._person(session, username)
        if user is None or runtime is None:
            return None
        return _describe(user, runtime.local.origin)

    async def directory(self, reader: InstanceOrigin, after: str | None) -> DirectoryPage | None:
        """Return the people who chose to be listed, for an instance that this one trusts.

        ``after`` is the last username of the page before. None for every other instance.
        """
        runtime = self.federation.runtime
        state = await self.federation.policy.read()
        if runtime is None or not state.shares_directory_with(reader):
            return None
        if after is not None and USERNAME_FORMAT.fullmatch(after) is None:
            return None
        async with self.session_factory() as session:
            listed = await self._listed(session, after)
            while unknown := [user.email for user in listed if user.username_locked_at is None]:
                # From now on somebody elsewhere may use these names for these people.
                for email in unknown:
                    with suppress(LookupError):  # The account was just deleted.
                        await lock_username(session, email)
                await session.commit()
                listed = await self._listed(session, after)
        return DirectoryPage(
            people=[_describe(user, runtime.local.origin) for user in listed[:DIRECTORY_PAGE_SIZE]],
            more=len(listed) > DIRECTORY_PAGE_SIZE,
        )

    async def _listed(self, session: AsyncSession, after: str | None) -> Sequence[User]:
        """Read one page of listed people, and one person more if there is another page."""
        statement = select(User).where(
            User.federation_listed.is_(True),
            User.is_active.is_(True),
            User.role != "system",
            User.username.is_not(None),
        )
        if after is not None:
            statement = statement.where(User.username > after)
        rows = await session.scalars(
            statement.order_by(User.username)
            .limit(DIRECTORY_PAGE_SIZE + 1)
            .execution_options(populate_existing=True)
        )
        return rows.all()

    async def read_avatar(self, username: str) -> bytes | None:
        """Return a discoverable person's avatar as WebP, without what else the file holds."""
        async with self.session_factory() as session:
            user = await self._person(session, username)
        if user is None or user.avatar_image_id is None:
            return None
        return await self.picture(user.avatar_image_id, user.email)

    async def picture(self, image_id: str, owner_email: str) -> bytes | None:
        """Return an avatar of this owner as WebP, or None if it is not a copy of their own."""
        if self.artifact_store is None:
            return None
        async with self.session_factory() as session:
            avatar = await get_current_avatar_reference(session, self.artifact_store, image_id)
        # Another owner's image can be linked by its ID.
        if avatar is None or avatar.owner_email != owner_email:
            return None
        try:
            content, _ = await self.artifact_store.async_load(
                avatar.namespace, avatar.artifact_id, avatar.filename
            )
        except FileNotFoundError:
            return None
        return await reencoded_image(content, AVATAR_SIZE)
