"""Grants to people on other instances: the one owner of ``federation_grants`` (spec 7.2).

A grant is created here for an owner of this instance and is the only thing that gives a
remote person access. It ends once and stays ended; sharing again makes a new grant. Every
change raises its version and, except for a decline, which comes from there, tells the
person's instance in the same transaction.

Lock order: the owner's account, the resource, the instance, the person, the grant, the
outbox. The functions that end grants because something else ended take only the last two,
so they fit into any transaction that holds the lock of what ended.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Sequence
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from pydantic import BaseModel
from sqlalchemy import ColumnElement, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.federation.access import (
    GrantAccess,
    SharedResource,
    SharedType,
    grant_of_caller,
    granted_resource,
)
from cognis.core.federation.errors import FederationSharingError
from cognis.core.federation.events import (
    EventKind,
    ResourceMetadata,
    ResourceStatus,
    ResourceType,
)
from cognis.core.federation.identity import (
    FederatedHandle,
    InstanceOrigin,
    origin_authority,
)
from cognis.core.federation.instances import as_utc, utc_now
from cognis.core.federation.outbox import OutboundEvent, enqueue_events
from cognis.core.federation.people import RemotePerson, to_person, use_person
from cognis.core.federation.profiles import public_name
from cognis.core.federation.service import FederationService
from cognis.core.inbox import stage_notification
from cognis.store.federation_models import (
    FederatedPrincipalRow,
    FederationGrantRow,
    FederationInstanceRow,
)
from cognis.store.models import InboxNotificationRow, User
from cognis.store.queries import get_active_user, lock_user
from cognis.store.usernames import lock_username

ACTIVE = ResourceStatus.ACTIVE.value
# Where an owner sees with whom they share something. Agents have no page for it yet.
_SHARED_AT = {
    SharedType.DOCUMENT.value: "/d/{}",
    SharedType.PROJECT.value: "/projects/{}?tab=sharing",
}


class GrantOrigin(StrEnum):
    """Why a grant exists. One person can have one active grant of each for a resource."""

    SHARE = "share"
    CHANNEL_SEND = "channel_send"
    PROJECT = "project"


class FederationGrant(BaseModel):
    """A grant as its owner sees it."""

    grant_id: str
    person: RemotePerson
    capabilities: list[str]
    origin: GrantOrigin
    version: int
    # ``active``, ``declined`` by the person, or ``revoked`` by the owner.
    status: str
    created_at: datetime
    updated_at: datetime


class InboxPublisher(Protocol):
    """Announces a committed inbox entry; ``InboxService`` is one."""

    async def publish(self, row: InboxNotificationRow | None) -> None:
        """Publish after the commit."""
        ...


class GrantService:
    """Creates, changes, ends and describes grants of every resource type.

    The methods that take a session run in the caller's transaction and never commit.
    """

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        federation: FederationService,
        access: GrantAccess,
        inbox: InboxPublisher,
    ) -> None:
        """``access`` knows which resource types can be shared."""
        self._session_factory = session_factory
        self._federation = federation
        self._access = access
        self._inbox = inbox

    # --- For the owner ---

    async def create(
        self,
        session: AsyncSession,
        *,
        owner_email: str,
        resource: SharedResource,
        target_ref: str,
        capabilities: Collection[str] = (),
        origin: GrantOrigin = GrantOrigin.SHARE,
    ) -> FederationGrantRow:
        """Share a resource of ``owner_email`` with a remote person.

        ``target_ref`` comes from a people search. Fixes the owner's username, because the
        other side stores it. Raises :class:`FederationSharingError`, also when the person
        has an active grant of the same origin; change that one instead.
        """
        shareable = self._access.shareable(resource.resource_type)
        if shareable is None:
            raise unsupported(resource.resource_type.value)
        wanted = self._capabilities(resource, capabilities)
        username = await lock_username(session, owner_email)
        await shareable.lock(session, resource, owner_email)
        if await self._access.title(session, resource, owner_email) is None:
            raise FederationSharingError(404, "not_found", "There is nothing to share here.")
        used = await use_person(session, target_ref)
        if used is None:
            raise FederationSharingError(
                404, "person_not_found", "This person is not known any more. Search again."
            )
        instance_id, instance_origin = used
        await self._require_active(session, instance_origin)
        if await self.active(session, resource, target_ref, origin=origin) is not None:
            raise FederationSharingError(
                409, "already_shared", "This is shared with this person already."
            )
        now = utc_now()
        grant = FederationGrantRow(
            grant_id=f"fgr_{uuid.uuid4().hex}",
            owner_email=owner_email,
            owner_username=username,
            resource_type=resource.resource_type.value,
            resource_id=resource.resource_id,
            document_kind=resource.document_kind,
            principal_id=target_ref,
            capabilities=wanted,
            origin=origin.value,
            version=1,
            status=ACTIVE,
            created_at=now,
            updated_at=now,
        )
        session.add(grant)
        await session.flush()
        await _announce(session, [grant])
        return grant

    async def change(
        self,
        session: AsyncSession,
        *,
        owner_email: str,
        grant_id: str,
        expected_version: int,
        capabilities: Collection[str],
    ) -> FederationGrantRow:
        """Replace what an active grant allows, if it is still the version that was reviewed."""
        grant = await session.get(FederationGrantRow, grant_id)
        if grant is None or grant.owner_email != owner_email:
            raise _no_grant()
        resource = granted_resource(grant)
        shareable = self._access.shareable(resource.resource_type)
        if shareable is None:
            raise unsupported(resource.resource_type.value)
        wanted = self._capabilities(resource, capabilities)
        await lock_user(session, owner_email, no_key=True)
        await shareable.lock(session, resource, owner_email)
        changed = await session.scalar(
            update(FederationGrantRow)
            .where(
                FederationGrantRow.grant_id == grant_id,
                FederationGrantRow.status == ACTIVE,
                FederationGrantRow.version == expected_version,
            )
            .values(
                capabilities=wanted,
                version=FederationGrantRow.version + 1,
                updated_at=utc_now(),
            )
            .returning(FederationGrantRow)
            .execution_options(populate_existing=True)
        )
        if changed is None:
            raise FederationSharingError(
                409, "version_conflict", "Access changed; reload sharing before retrying."
            )
        await _announce(session, [changed])
        return changed

    async def revoke(
        self, session: AsyncSession, *, owner_email: str, grant_id: str
    ) -> FederationGrantRow:
        """End a grant. One that ended already, for either reason, stays as it is."""
        await _end(
            session,
            FederationGrantRow.grant_id == grant_id,
            FederationGrantRow.owner_email == owner_email,
        )
        grant = await session.get(FederationGrantRow, grant_id, populate_existing=True)
        if grant is None or grant.owner_email != owner_email:
            raise _no_grant()
        return grant

    async def active(
        self,
        session: AsyncSession,
        resource: SharedResource,
        target_ref: str,
        *,
        origin: GrantOrigin | None = None,
    ) -> FederationGrantRow | None:
        """Return a person's active grant for a resource, of any origin by default."""
        statement = (
            select(FederationGrantRow)
            .where(
                FederationGrantRow.resource_type == resource.resource_type.value,
                FederationGrantRow.resource_id == resource.resource_id,
                FederationGrantRow.principal_id == target_ref,
                FederationGrantRow.status == ACTIVE,
            )
            .order_by(FederationGrantRow.created_at)
            .limit(1)
        )
        if origin is not None:
            statement = statement.where(FederationGrantRow.origin == origin.value)
        grant: FederationGrantRow | None = await session.scalar(statement)
        return grant

    async def was_revoked(
        self, session: AsyncSession, resource: SharedResource, target_ref: str
    ) -> bool:
        """Tell whether the owner's last word about this person and resource was to end it.

        For what shares something along the way, such as a message: it must not give back
        what the owner took away. The owner can still share it again on purpose.
        """
        newest = await session.scalar(
            select(FederationGrantRow.status)
            .where(
                FederationGrantRow.resource_type == resource.resource_type.value,
                FederationGrantRow.resource_id == resource.resource_id,
                FederationGrantRow.principal_id == target_ref,
            )
            .order_by(
                # An active one of any origin wins.
                (FederationGrantRow.status == ACTIVE).desc(),
                FederationGrantRow.updated_at.desc(),
            )
            .limit(1)
        )
        return bool(newest == ResourceStatus.REVOKED.value)

    async def list_grants(
        self,
        session: AsyncSession,
        *,
        owner_email: str,
        resource: SharedResource,
        active: int | None = None,
    ) -> list[FederationGrant]:
        """List an owner's grants for one resource, ended ones too, the newest first.

        With ``active``, only so many of those that give access now.
        """
        rows = await session.execute(
            select(FederationGrantRow, FederatedPrincipalRow, FederationInstanceRow.origin)
            .join(
                FederatedPrincipalRow,
                FederatedPrincipalRow.principal_id == FederationGrantRow.principal_id,
            )
            .join(
                FederationInstanceRow,
                FederationInstanceRow.instance_id == FederatedPrincipalRow.instance_id,
            )
            .where(
                FederationGrantRow.owner_email == owner_email,
                FederationGrantRow.resource_type == resource.resource_type.value,
                FederationGrantRow.resource_id == resource.resource_id,
                *([] if active is None else [FederationGrantRow.status == ACTIVE]),
            )
            .order_by(FederationGrantRow.created_at.desc(), FederationGrantRow.grant_id)
            .limit(active)
        )
        return [
            FederationGrant(
                grant_id=grant.grant_id,
                person=to_person(principal, origin),
                capabilities=grant.capabilities,
                origin=GrantOrigin(grant.origin),
                version=grant.version,
                status=grant.status,
                created_at=grant.created_at,
                updated_at=grant.updated_at,
            )
            for grant, principal, origin in rows.tuples()
        ]

    # --- For the person's instance ---

    async def read(
        self, origin: InstanceOrigin, username: str, grant_id: str
    ) -> ResourceMetadata | None:
        """Tell a remote person the state of a grant of theirs (a ``ResourceReader``).

        An active grant that cannot be used at the moment, because the owner is disabled
        for example, has no answer. The other side then keeps what it has and asks again,
        while an ended grant would never come back.
        """
        runtime = self._federation.runtime
        if runtime is None:
            return None
        async with self._session_factory() as session:
            grant = await session.scalar(grant_of_caller(origin, username, grant_id))
            if grant is None:
                return None
            title, name = "", ""
            last_result_at: datetime | None = None
            if grant.status == ACTIVE:
                access = await self._access.authorize(session, origin, username, grant_id)
                if access is None:
                    return None
                found = access.title
                shareable = self._access.shareable(access.resource.resource_type)
                if shareable is not None and shareable.last_result_at is not None:
                    last_result_at = await shareable.last_result_at(session, access)
                owner = await session.get(User, grant.owner_email)
                title, name = found, public_name(owner) if owner else ""
        return ResourceMetadata(
            status=ResourceStatus(grant.status),
            version=grant.version,
            kind=grant.resource_type,
            title=title,
            owner_handle=str(
                FederatedHandle(grant.owner_username, origin_authority(runtime.local.origin))
            ),
            owner_name=name,
            capabilities=grant.capabilities,
            agent_id=grant.resource_id
            if grant.status == ACTIVE and grant.resource_type == SharedType.AGENT
            else None,
            last_result_at=None if last_result_at is None else as_utc(last_result_at),
        )

    async def decline(self, origin: InstanceOrigin, username: str, grant_id: str) -> str | None:
        """End a grant because the person does not want it, and tell the owner.

        Returns the grant's status, or None when it is not theirs. A grant that ended
        already, whoever was faster, stays as it is.
        """
        notice = None
        async with self._session_factory() as session:
            theirs = grant_of_caller(origin, username, grant_id)
            grant = await session.scalar(theirs)
            if grant is None:
                return None
            if grant.owner_email is not None:
                # The notice refers to the account, which a deletion locks before its grants.
                await lock_user(session, grant.owner_email, no_key=True)
            grant = await session.scalar(
                theirs.with_for_update(of=FederationGrantRow).execution_options(
                    populate_existing=True
                )
            )
            assert grant is not None
            # Also decides between two requests on SQLite, which ignores the lock above.
            declined = await session.scalar(
                update(FederationGrantRow)
                .where(FederationGrantRow.grant_id == grant_id, FederationGrantRow.status == ACTIVE)
                .values(
                    status=ResourceStatus.DECLINED.value,
                    version=FederationGrantRow.version + 1,
                    updated_at=utc_now(),
                )
                .returning(FederationGrantRow)
                .execution_options(populate_existing=True)
            )
            if declined is not None:
                notice = await self._stage_declined(session, declined, origin)
            await session.refresh(grant)
            status: str = grant.status
            await session.commit()
        await self._inbox.publish(notice)
        return status

    async def _stage_declined(
        self, session: AsyncSession, grant: FederationGrantRow, origin: InstanceOrigin
    ) -> InboxNotificationRow | None:
        if grant.owner_email is None or await get_active_user(session, grant.owner_email) is None:
            return None
        principal = await session.get(FederatedPrincipalRow, grant.principal_id)
        assert principal is not None
        person = to_person(principal, origin)
        title = await self._access.title(session, granted_resource(grant), grant.owner_email)
        what = f"{grant.resource_type} “{title}”" if title else grant.resource_type
        return stage_notification(
            session,
            user_email=grant.owner_email,
            kind="federation.share.declined",
            title="Share declined",
            body=f"{person.display_name} ({person.handle}) declined your {what}.",
            href=_SHARED_AT.get(grant.resource_type, "/notifications").format(grant.resource_id),
        )

    # --- Rules ---

    def _capabilities(self, resource: SharedResource, wanted: Collection[str]) -> list[str]:
        shareable = self._access.shareable(resource.resource_type)
        allowed = shareable.capabilities if shareable else frozenset()
        if not allowed.issuperset(wanted):
            raise FederationSharingError(
                422, "invalid_capabilities", "This cannot be allowed for what is shared."
            )
        return sorted(set(wanted))

    async def _require_active(self, session: AsyncSession, origin: InstanceOrigin) -> None:
        if not (await self._federation.policy.read_in(session)).active_toward(origin):
            raise FederationSharingError(
                409,
                "federation_inactive",
                "Sharing with people on this instance is not available at the moment.",
            )


async def revoke_grants_for_resource(
    session: AsyncSession, resource_type: str, resource_ids: Collection[str]
) -> int:
    """End every grant for resources that are being deleted, trashed or archived.

    Call it in the transaction that ends the resources, under their locks. Never commits.
    """
    if not resource_ids:
        return 0
    return await _end(
        session,
        FederationGrantRow.resource_type == resource_type,
        FederationGrantRow.resource_id.in_(resource_ids),
    )


async def revoke_grants_of_owner(session: AsyncSession, owner_email: str) -> int:
    """End every grant of an account that is being deleted, under its lock."""
    return await _end(session, FederationGrantRow.owner_email == owner_email)


async def revoke_grants(session: AsyncSession, grant_ids: Collection[str]) -> int:
    """End these grants, for a reconciler that found their resources gone."""
    return await _end(session, FederationGrantRow.grant_id.in_(grant_ids))


def unsupported(resource_type: str) -> FederationSharingError:
    """The refusal of a type that cannot be shared with remote people."""
    return FederationSharingError(
        422,
        "remote_person_unsupported",
        f"Sharing a {resource_type} with people on other Cognis instances is not available.",
    )


def _no_grant() -> FederationSharingError:
    return FederationSharingError(404, "not_found", "This share does not exist.")


async def _end(session: AsyncSession, *which: ColumnElement[bool]) -> int:
    # In one order, so that two callers that end some of the same grants cannot deadlock.
    ids = (
        await session.scalars(
            select(FederationGrantRow.grant_id)
            .where(FederationGrantRow.status == ACTIVE, *which)
            .order_by(FederationGrantRow.grant_id)
            .with_for_update()
        )
    ).all()
    if not ids:
        return 0
    ended = (
        await session.scalars(
            update(FederationGrantRow)
            .where(FederationGrantRow.grant_id.in_(ids), FederationGrantRow.status == ACTIVE)
            .values(
                status=ResourceStatus.REVOKED.value,
                version=FederationGrantRow.version + 1,
                updated_at=utc_now(),
            )
            .returning(FederationGrantRow)
            .execution_options(populate_existing=True)
        )
    ).all()
    await _announce(session, ended)
    return len(ended)


async def renew_grants(session: AsyncSession, resource: SharedResource) -> None:
    """Let everybody who has a resource read its metadata again, because something in it is new.

    Runs in the transaction of the change, after the lock of the resource.
    """
    grants = await session.scalars(
        update(FederationGrantRow)
        .where(
            FederationGrantRow.resource_type == resource.resource_type.value,
            FederationGrantRow.resource_id == resource.resource_id,
            FederationGrantRow.status == ACTIVE,
        )
        .values(version=FederationGrantRow.version + 1)
        .returning(FederationGrantRow)
        .execution_options(populate_existing=True)
    )
    await _announce(session, grants.all())


async def _announce(session: AsyncSession, grants: Sequence[FederationGrantRow]) -> None:
    """Tell each grant's person that it has a new version."""
    if not grants:
        return
    people = {
        principal_id: (instance_id, username)
        for principal_id, instance_id, username in (
            await session.execute(
                select(
                    FederatedPrincipalRow.principal_id,
                    FederatedPrincipalRow.instance_id,
                    FederatedPrincipalRow.username,
                ).where(FederatedPrincipalRow.principal_id.in_({g.principal_id for g in grants}))
            )
        ).tuples()
    }
    await enqueue_events(
        session,
        [
            OutboundEvent(
                instance_id=people[grant.principal_id][0],
                kind=EventKind.RESOURCE_UPDATED,
                resource_type=ResourceType.GRANT,
                resource_id=grant.grant_id,
                recipient=people[grant.principal_id][1],
                version=grant.version,
            )
            for grant in grants
        ],
    )
