"""Who on another instance may use what here: the one predicate (spec section 7.2).

Every request of a remote person for a shared resource goes through
:meth:`GrantAccess.authorize`. Nothing it finds is kept, so a revoke, a block, turning
federation off and disabling the owner all apply to the next request. Local access checks
never look here, and this one never looks at them for the remote person, only for the
owner.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Collection
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from sqlalchemy import Select, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from cognis.core.federation.identity import FederatedHandle, InstanceOrigin, origin_authority
from cognis.core.federation.policy import FederationPolicy
from cognis.core.federation.text import MAX_TITLE_LENGTH, clean_line
from cognis.store.federation_models import (
    FederatedPrincipalRow,
    FederationGrantRow,
    FederationInstanceRow,
    FederationUserBlockRow,
)
from cognis.store.models import User


class SharedType(StrEnum):
    """What can be shared with a person on another instance."""

    DOCUMENT = "document"
    AGENT = "agent"
    PROJECT = "project"


@dataclass(frozen=True, slots=True)
class SharedResource:
    """One thing that its owner shares."""

    resource_type: SharedType
    # Lineage ID, agent ID or project ID.
    resource_id: str
    # ``deliverable`` or ``artifact``; only for documents.
    document_kind: str | None = None


@dataclass(frozen=True, slots=True)
class ShareableType:
    """What one resource type adds to sharing. Register it with ``GrantAccess.register``.

    Both functions get the session of the caller's transaction, the resource and the
    owner's email, and never commit.
    """

    # Everything a grant of this type can allow beyond reading.
    capabilities: frozenset[str]
    # Locks the resource, so that its deletion waits for a grant that is being created, or
    # the other way round. Whether it exists is not its question.
    lock: Callable[[AsyncSession, SharedResource, str], Awaitable[None]]
    # Returns the title while the owner may share the resource and it can be used, and None
    # otherwise. Asked for every request, so it applies the live local rules and no cache.
    title: Callable[[AsyncSession, SharedResource, str], Awaitable[str | None]]
    # Returns when the last work ended that somebody with this access is told about.
    last_result_at: Callable[[AsyncSession, FederatedAccess], Awaitable[datetime | None]] | None = (
        None
    )


@dataclass(frozen=True, slots=True)
class FederatedAccess:
    """Proof that a remote person may use a resource now. Do not keep it."""

    grant_id: str
    grant_version: int
    principal_id: str
    # How the person is shown. For a program with an access key, the name of the key.
    handle: FederatedHandle | str
    # On whose authority: the local owner.
    owner_email: str
    resource: SharedResource
    title: str
    capabilities: frozenset[str]
    # The project that gives access to an agent or a document, if it was not shared alone.
    project_id: str | None = None


async def owners_who_blocked(
    session: AsyncSession, principal_id: str, emails: Collection[str]
) -> set[str]:
    """Return who of these accounts blocked a remote person, or everybody on their instance."""
    rows = await session.scalars(
        select(FederationUserBlockRow.user_email).where(
            FederationUserBlockRow.user_email.in_(emails),
            FederatedPrincipalRow.principal_id == principal_id,
            or_(
                FederationUserBlockRow.principal_id == FederatedPrincipalRow.principal_id,
                FederationUserBlockRow.instance_id == FederatedPrincipalRow.instance_id,
            ),
        )
    )
    return set(rows)


def granted_resource(grant: FederationGrantRow) -> SharedResource:
    """Return what a grant is about."""
    return SharedResource(SharedType(grant.resource_type), grant.resource_id, grant.document_kind)


def grant_of_caller(
    origin: InstanceOrigin, username: str, grant_id: str
) -> Select[tuple[FederationGrantRow]]:
    """Select a grant, whatever its status, only if it belongs to this remote person."""
    return (
        select(FederationGrantRow)
        .join(FederatedPrincipalRow)
        .join(FederationInstanceRow)
        .where(
            FederationGrantRow.grant_id == grant_id,
            FederatedPrincipalRow.username == username,
            FederationInstanceRow.origin == origin,
        )
    )


class GrantAccess:
    """The predicate, and the resource types it knows."""

    def __init__(self, policy: FederationPolicy) -> None:
        """Knows no type yet, so nothing can be shared."""
        self._policy = policy
        self._types: dict[SharedType, ShareableType] = {}

    def register(self, resource_type: SharedType, shareable: ShareableType) -> None:
        """Make a resource type shareable. Once per type, before requests are served."""
        if resource_type in self._types:
            raise ValueError(f"{resource_type} is registered already")
        self._types[resource_type] = shareable

    def shareable(self, resource_type: SharedType) -> ShareableType | None:
        """Return what a type registered, or None while it cannot be shared."""
        return self._types.get(resource_type)

    async def title(
        self, session: AsyncSession, resource: SharedResource, owner_email: str | None
    ) -> str | None:
        """Return the title if the resource can be used on this owner's authority now."""
        shareable = self._types.get(resource.resource_type)
        if shareable is None or owner_email is None:
            return None
        owner = select(User.email).where(
            User.email == owner_email, User.is_active.is_(True), User.role != "system"
        )
        if await session.scalar(owner) is None:
            return None
        title = await shareable.title(session, resource, owner_email)
        return None if title is None else clean_line(title, MAX_TITLE_LENGTH)

    async def authorize_person(
        self,
        session: AsyncSession,
        principal_id: str,
        grant_id: str,
        *,
        capability: str | None = None,
        lock: bool = False,
    ) -> FederatedAccess | None:
        """Do the same as :meth:`authorize` for a person that a verified request named before.

        For work that goes on after the request was checked: it carries the person's ID, and
        this asks again whether they may still use the grant.
        """
        person = (
            await session.execute(
                select(FederationInstanceRow.origin, FederatedPrincipalRow.username)
                .join(FederatedPrincipalRow)
                .where(FederatedPrincipalRow.principal_id == principal_id)
            )
        ).one_or_none()
        if person is None:
            return None
        return await self.authorize(
            session,
            InstanceOrigin(person.origin),
            person.username,
            grant_id,
            capability=capability,
            lock=lock,
        )

    async def authorize(
        self,
        session: AsyncSession,
        origin: InstanceOrigin,
        username: str,
        grant_id: str,
        *,
        capability: str | None = None,
        lock: bool = False,
    ) -> FederatedAccess | None:
        """Decide about one request of ``@username`` on the instance at ``origin``.

        Both come from a verified request. None means that the caller answers 404, the same
        for every reason. ``capability`` is what the operation needs beyond reading.
        ``lock`` keeps the grant as it is until the caller's transaction ends; take it
        after a lock on the resource, for work that must not start once access ended.
        """
        if not (await self._policy.read_in(session)).active_toward(origin):
            return None
        statement = (
            grant_of_caller(origin, username, grant_id)
            .where(FederationGrantRow.status == "active")
            .execution_options(populate_existing=True)
        )
        if lock:
            statement = statement.with_for_update(of=FederationGrantRow)
        grant = await session.scalar(statement)
        if grant is None or grant.owner_email is None:
            return None
        resource = granted_resource(grant)
        title = await self.title(session, resource, grant.owner_email)
        if title is None:
            return None
        if capability is not None and capability not in grant.capabilities:
            return None
        return FederatedAccess(
            grant_id=grant.grant_id,
            grant_version=grant.version,
            principal_id=grant.principal_id,
            handle=FederatedHandle(username, origin_authority(origin)),
            owner_email=grant.owner_email,
            resource=resource,
            title=title,
            capabilities=frozenset(grant.capabilities),
        )

    async def authorize_resource(
        self,
        session: AsyncSession,
        origin: InstanceOrigin,
        username: str,
        resource: SharedResource,
        *,
        capability: str | None = None,
        lock: bool = False,
    ) -> FederatedAccess | None:
        """Decide like :meth:`authorize` for a request that names the resource, not a grant.

        A person can have several grants for one resource; any of them is enough.
        """
        grant_ids = await session.scalars(
            select(FederationGrantRow.grant_id)
            .join(FederatedPrincipalRow)
            .join(FederationInstanceRow)
            .where(
                FederationInstanceRow.origin == origin,
                FederatedPrincipalRow.username == username,
                FederationGrantRow.resource_type == resource.resource_type.value,
                FederationGrantRow.resource_id == resource.resource_id,
                FederationGrantRow.status == "active",
            )
            .order_by(FederationGrantRow.created_at, FederationGrantRow.grant_id)
        )
        for grant_id in grant_ids.all():
            access = await self.authorize(
                session, origin, username, grant_id, capability=capability, lock=lock
            )
            if access is not None:
                return access
        return None
