"""Sharing between instances, put together from its parts (spec sections 7, 8 and 13).

This is what features and transports use. A resource type becomes shareable with
``sharing.access.register(...)``; see :class:`cognis.core.federation.access.ShareableType`.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.contact_changes import ContactChanges
from cognis.core.federation.access import GrantAccess
from cognis.core.federation.channels import RemoteChannels
from cognis.core.federation.directory import DirectoryCopies
from cognis.core.federation.errors import FederationSharingError
from cognis.core.federation.events import ResourceType
from cognis.core.federation.grants import GrantService, InboxPublisher
from cognis.core.federation.incoming import (
    IncomingItem,
    IncomingItemPage,
    IncomingItems,
    ItemChoices,
)
from cognis.core.federation.people import PeopleDirectory
from cognis.core.federation.profiles import LocalProfiles
from cognis.core.federation.project_marks import ProjectMarks
from cognis.core.federation.project_reads import ProjectReads
from cognis.core.federation.service import FederationService
from cognis.core.federation.shared_channels import SharedChannels
from cognis.core.federation.shared_documents import SharedDocuments, split_item
from cognis.core.federation.shared_projects import SharedProjects
from cognis.core.federation.short_handles import ShortHandles
from cognis.core.invariants.federation import revoke_grants_without_resource


class FederationSharing:
    """Both sides of sharing. Exists also while federation cannot be active."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        federation: FederationService,
        *,
        inbox: InboxPublisher,
        chats: ContactChanges,
        artifact_store: Any,
    ) -> None:
        """Registers with ``federation``, so create it before the federation workers run."""
        self._session_factory = session_factory
        self.federation = federation
        # As the owner's instance.
        self.profiles = LocalProfiles(session_factory, federation, artifact_store)
        self.short_handles = ShortHandles(session_factory, federation)
        self.access = GrantAccess(federation.policy)
        self.grants = GrantService(session_factory, federation, self.access, inbox)
        self.channels = RemoteChannels(session_factory, federation, self.grants, self.profiles)
        self.project_reads = ProjectReads(
            session_factory, federation, self.access, self.grants, self.profiles
        )
        # As the recipient's instance.
        self.people = PeopleDirectory(session_factory, federation, artifact_store)
        self.directories = DirectoryCopies(session_factory, federation)
        self.incoming = IncomingItems(session_factory, federation, self.people, inbox, chats)
        marks = ProjectMarks(session_factory)
        self.documents = SharedDocuments(federation, self.incoming, marks)
        self.chats = SharedChannels(session_factory, federation, self.incoming)
        self.projects = SharedProjects(session_factory, federation, self.incoming, marks)

        federation.serve_resources(ResourceType.GRANT, self.grants.read)
        federation.handle_changes(ResourceType.GRANT, self.incoming.apply)
        federation.serve_resources(ResourceType.CHANNEL, self.channels.read)
        federation.handle_changes(ResourceType.CHANNEL, self.incoming.apply)
        federation.handle_activity(ResourceType.CHANNEL, self.incoming.note_activity)
        federation.handle_changes(ResourceType.PROFILE, self.people.apply)

    async def list_items(self, email: str, **options: Any) -> IncomingItemPage:
        """List what others shared with a person. The options are those of ``IncomingItems``.

        The last page of starred documents also has those that they starred in projects.
        """
        page = await self.incoming.list_items(email, **options)
        if (
            options.get("starred")
            and options.get("kind") in {None, "document"}
            and page.next_cursor is None
        ):
            found = await self.documents.starred(email, options.get("query", ""))
            page = page.model_copy(update={"items": [*page.items, *found]})
        return page

    async def choose(self, email: str, item_id: str, choices: ItemChoices) -> IncomingItem:
        """Store what a person decided for themselves about an item, or a document of a project."""
        if split_item(item_id)[1] is not None:
            return await self.documents.choose(email, item_id, choices)
        return await self.incoming.choose(email, item_id, choices)

    async def target_of(self, person: str) -> str:
        """Return the ``target_ref`` for sharing with a person on another instance.

        ``person`` is one already, or an exact handle, which is looked up on its instance. So
        hold no database session. Raises :class:`FederationSharingError`.
        """
        if not person.startswith("@"):
            return person
        found = await self.people.search(person)
        if found.people:
            return found.people[0].target_ref
        if found.lookup == "unreachable":
            raise FederationSharingError(
                503,
                "federation_unreachable",
                "This person's Cognis could not be reached. Try again later.",
            )
        raise FederationSharingError(
            422,
            "person_not_found",
            "Nobody was found by this handle. Check it, or ask the person whether they can be "
            "found from other instances.",
        )

    async def maintain(self) -> None:
        """Refresh profiles, repair, and forget what nobody needs. Run it with a lease."""
        async with self._session_factory() as session:
            await revoke_grants_without_resource(session)
        await self.channels.maintain()
        await self.incoming.remove_ended()
        await self.people.forget()
        await self.people.refresh_due()  # Last, because it depends on others.
