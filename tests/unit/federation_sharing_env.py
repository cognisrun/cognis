"""Sharing between instances in tests: one side in this process, the other one scripted.

The tests register projects, which cannot be shared with remote people yet. What they
register is a complete example of a resource type.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any
from urllib.parse import unquote

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from cognis.artifacts.store import ArtifactStore, ArtifactStoreConfig
from cognis.core.contact_changes import ContactChanges
from cognis.core.document_people import DocumentPeople
from cognis.core.events import EventBus
from cognis.core.federation.access import ShareableType, SharedResource, SharedType
from cognis.core.federation.events import (
    EventKind,
    FederationEvent,
    ResourceMetadata,
    ResourceType,
)
from cognis.core.federation.identity import InstanceOrigin, origin_authority
from cognis.core.federation.instances import ensure_instance
from cognis.core.federation.intake import RemoteChange
from cognis.core.federation.local import FederationUnavailableReason
from cognis.core.federation.people import remember_person
from cognis.core.federation.service import FederationService
from cognis.core.federation.sharing import FederationSharing
from cognis.core.inbox import InboxService
from cognis.store.federation_models import FederationInboundSyncRow
from cognis.store.models import InboxNotificationRow, ProjectRow
from cognis.store.queries import create_project, lock_resource_share_transition
from tests.unit.federation_env import A, Call, Network, Replica, answer

WEBFINGER = "/.well-known/webfinger?resource="

# What can be shared, what archiving it touches, and what else keeps a remote person.
TABLES = (
    "projects",
    "agents",
    "skill_shares",
    "package_audiences",
    "credentials",
    "artifacts",
    "deliverables",
    "work_live_revisions",
    "agent_grants",
    "a2a_tasks",
)


async def lock_project(session: AsyncSession, resource: SharedResource, owner_email: str) -> None:
    await lock_resource_share_transition(
        session, resource_type="project", resource_id=resource.resource_id
    )


async def project_title(
    session: AsyncSession, resource: SharedResource, owner_email: str
) -> str | None:
    title: str | None = await session.scalar(
        select(ProjectRow.name).where(
            ProjectRow.project_id == resource.resource_id,
            ProjectRow.owner_email == owner_email,
            ProjectRow.status == "active",
        )
    )
    return title


PROJECT = ShareableType(
    capabilities=frozenset({"documents", "agents"}), lock=lock_project, title=project_title
)


def document_people(factory: Any, store: ArtifactStore) -> DocumentPeople:
    """Build the sharing of documents for an application that cannot federate."""
    federation = FederationService(
        factory,
        controller_id="test",
        deployment_problem=FederationUnavailableReason.NO_PUBLIC_HTTPS_ORIGIN,
    )
    sharing = FederationSharing(
        factory,
        federation,
        inbox=InboxService(factory, EventBus()),
        chats=ContactChanges(EventBus()),
        artifact_store=store,
    )
    return DocumentPeople(factory, sharing)


class Side:
    """One controller of an instance, with its sharing and what its inbox announced."""

    def __init__(self, replica: Replica, tmp_path: Path) -> None:
        self.replica = replica
        self.factory = replica.factory
        self.announced: list[InboxNotificationRow] = []
        self.store = ArtifactStore(
            ArtifactStoreConfig(
                backend="filesystem", path=str(tmp_path / "artifacts"), signing_secret="synthetic"
            )
        )
        self.events = EventBus()
        self.sharing = FederationSharing(
            replica.factory,
            replica.service,
            inbox=self,
            chats=ContactChanges(self.events),
            artifact_store=self.store,
        )
        self.incoming = self.sharing.incoming
        self.people = self.sharing.people
        self.grants = self.sharing.grants

    async def publish(self, row: InboxNotificationRow | None) -> None:
        if row is not None:
            self.announced.append(row)

    async def deliver(self, change: RemoteChange) -> str | None:
        """Handle a change as the intake does, and return the ID of its item."""
        item_id = await self.incoming.receive(change)
        async with self.factory() as session:
            await session.execute(
                delete(FederationInboundSyncRow).where(
                    FederationInboundSyncRow.generation == change.generation
                )
            )
            await session.commit()
        return item_id

    async def add_project(self, owner_email: str, name: str = "Garden") -> SharedResource:
        async with self.factory() as session:
            project = await create_project(session, owner_email=owner_email, name=name)
            await session.commit()
        return SharedResource(SharedType.PROJECT, project.project_id)

    async def meet(self, username: str = "bob", origin: InstanceOrigin = A) -> str:
        """Know a remote person, as after a search, and return their ``target_ref``."""
        async with self.factory() as session:
            instance_id = await ensure_instance(session, origin)
            principal = await remember_person(session, instance_id, username)
            await session.commit()
        return principal.principal_id


def metadata(version: int = 1, **overrides: Any) -> dict[str, Any]:
    """What bob on A says about something of his."""
    return {
        "status": "active",
        "version": version,
        "kind": "document",
        "title": "Trip plan",
        "owner_handle": "@bob@a.example.org",
        "owner_name": "Bob Example",
        "capabilities": ["comment"],
        **overrides,
    }


def profile(username: str = "bob", **overrides: Any) -> dict[str, Any]:
    """What A says about a person of its own."""
    return {
        "handle": f"@{username}@a.example.org",
        "display_name": "Bob Example",
        "bio": "Gardener",
        "avatar": False,
        "version": 1,
        **overrides,
    }


class Elsewhere:
    """Another instance, reduced to its answers."""

    def __init__(self, network: Network, origin: InstanceOrigin = A) -> None:
        self.network = network
        self.origin = origin
        self.resources: dict[str, dict[str, Any]] = {}
        self.profiles: dict[str, dict[str, Any]] = {}
        self.avatars: dict[str, bytes] = {}
        # What it answers to WebFinger, by address. Anything else gets a 404.
        self.accounts: dict[str, Any] = {}
        self.declined: list[tuple[str, str]] = []
        network.instances[origin] = self

    async def __call__(self, call: Call) -> Any:
        path = call.target.removeprefix("/federation/v1/")
        name = path.split("/")[-1]
        if path.startswith(WEBFINGER):
            assert call.subject == ""
            named = self.accounts.get(unquote(path.removeprefix(WEBFINGER)))
            return answer(404) if named is None else answer(200, named)
        if path == "events":
            return answer(202, {"status": "accepted"})
        if path.startswith("resources/"):
            return answer(200, self.resources[name]) if name in self.resources else answer(404)
        if path.endswith("/decline"):
            self.declined.append((path.split("/")[1], call.subject))
            return answer(200, {"status": "declined"})
        assert path.startswith("profiles/")
        if name == "avatar":
            return answer(200, self.avatars[path.split("/")[1]])
        return answer(200, self.profiles[name]) if name in self.profiles else answer(404)

    @property
    def asked(self) -> list[tuple[str, str]]:
        """Every request that arrived here, and as whom."""
        return [
            (f"{call.method} {call.target.removeprefix('/federation/v1/')}", call.subject)
            for call in self.network.calls
            if call.origin == self.origin
        ]

    @property
    def signed(self) -> list[tuple[str, str]]:
        """The requests that name who asks, so all but those to WebFinger."""
        return [(asked, subject) for asked, subject in self.asked if subject]

    async def tell(
        self, side: Side, resource_id: str, version: int = 1, *, recipient: str = "alice"
    ) -> None:
        """Send an event about a resource."""
        await side.replica.know(self.origin)
        await arrive(side, self.origin, resource_id, version, recipient=recipient)


async def arrive(
    side: Side, origin: InstanceOrigin, resource_id: str, version: int, *, recipient: str = "alice"
) -> None:
    """Accept an event of a known instance, which then waits for the intake."""
    event = FederationEvent(
        event_id=f"event-{resource_id}-{version}-0123456789",
        kind=EventKind.RESOURCE_UPDATED,
        resource_type=ResourceType.GRANT,
        resource_id=resource_id,
        recipient=recipient,
        version=version,
    )
    assert await side.replica.service.intake.accept(origin, event)


async def change(
    side: Side,
    resource_id: str,
    version: int = 1,
    *,
    origin: InstanceOrigin = A,
    email: str = "alice@example.com",
    **overrides: Any,
) -> RemoteChange:
    """What the intake hands to the handler, once an event arrived and the resource was read."""
    ids = await side.replica.know(origin)
    await arrive(side, origin, resource_id, version)
    [waiting] = [
        row
        for row in await side.replica.rows(FederationInboundSyncRow)
        if (row.instance_id, row.resource_id) == (ids[origin], resource_id)
    ]
    overrides.setdefault("owner_handle", f"@bob@{origin_authority(origin)}")
    return RemoteChange(
        instance_id=ids[origin],
        origin=origin,
        kind=EventKind.RESOURCE_UPDATED,
        resource_type=ResourceType.GRANT,
        resource_id=resource_id,
        version=version,
        generation=waiting.generation,
        recipient_email=email,
        resource=ResourceMetadata.model_validate(metadata(version, **overrides)),
    )
