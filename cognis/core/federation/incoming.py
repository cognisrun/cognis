"""What people on other instances share with, or start toward, people here (spec section 8).

The one owner of ``federation_inbound_items`` and ``federation_user_blocks``. An item gives
no access here; it only lists what its owner lets a person use over there.

The sender must not learn who exists here, who blocked them, or who has too many waiting
items. So receiving an item writes to the local database and does nothing else, and nothing
is sent to the other instance before the person opened, accepted or declined something
from there. ``answered_at`` records that moment.

Every change of an item or block first locks the person's account. That puts accepting,
declining, blocking and arriving changes of one person into one order, on every replica,
and it makes the limits exact. An item that ended never changes again.

An accepted chat also has a conversation here, which is only its place in the person's chat
list. It holds no messages, and no turn can run in it.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal, cast

from prometheus_client import Counter
from pydantic import BaseModel
from sqlalchemy import ColumnElement, and_, delete, exists, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.a2a_remote import remote_agent_alias
from cognis.core.agent_registry import REMOTE_CONTACT_AGENT_ID
from cognis.core.contact_changes import ContactChanges
from cognis.core.federation.errors import FederationSharingError
from cognis.core.federation.events import ResourceMetadata, ResourceStatus, ResourceType
from cognis.core.federation.grants import InboxPublisher
from cognis.core.federation.identity import (
    FederatedHandle,
    InstanceOrigin,
    InvalidIdentityError,
    canonicalize_origin,
    handle_origin,
    origin_authority,
    parse_handle,
)
from cognis.core.federation.instances import affected_rows, as_utc, dialect_insert, utc_now
from cognis.core.federation.intake import RemoteChange, is_latest
from cognis.core.federation.outbox import enqueue_decline
from cognis.core.federation.people import (
    PeopleDirectory,
    RemotePerson,
    remember_person,
    to_person,
)
from cognis.core.federation.policy import FederationMode, FederationState
from cognis.core.federation.remote import MetadataUnavailableError, read_metadata
from cognis.core.federation.service import FederationService
from cognis.core.federation.text import MAX_TITLE_LENGTH, clean_line
from cognis.core.inbox import stage_notification
from cognis.store.federation_models import (
    A2ARemoteTaskRow,
    FederatedPrincipalRow,
    FederationInboundItemRow,
    FederationInstanceRow,
    FederationProjectMarkRow,
    FederationUserBlockRow,
)
from cognis.store.models import Conversation, InboxNotificationRow, User
from cognis.store.queries import (
    create_conversation,
    lock_user,
    touch_sidebar_metadata_revision,
)
from cognis.store.usernames import lock_username

MAX_PENDING_PER_INSTANCE = 20
MAX_PENDING = 100
MAX_LISTED = 100
# How long after its arrival an item counts for these limits although its owner withdrew it.
_PLACE_LIFETIME = timedelta(days=1)
_ENDED_ITEM_LIFETIME = timedelta(days=30)
# Until the person renames a chat it has the title that its owner gave it.
_CHAT_TITLE_SOURCE = "app_contact"
# Where the UI lists these items: the Library's "Shared with me".
_ITEMS_HREF = "/library?lib_tab=shared"

ItemKind = Literal["document", "channel", "agent", "project"]
ItemStatus = Literal["pending", "accepted", "declined", "revoked", "ended"]
OPEN_STATUSES: tuple[ItemStatus, ...] = ("pending", "accepted")
BlockTarget = Literal["person", "instance"]

# What each kind of remote resource can be to a person here. A newer instance may send
# other kinds; those are ignored.
_KINDS: dict[ResourceType, frozenset[str]] = {
    ResourceType.GRANT: frozenset({"document", "agent", "project"}),
    ResourceType.CHANNEL: frozenset({"channel"}),
}

INCOMING_ITEMS = Counter(
    "cognis_federation_incoming_items_total",
    "Changes of items from other instances by what became of them",
    ["outcome"],
)


class IncomingItem(BaseModel):
    """Something from another instance, as its recipient sees it."""

    item_id: str
    kind: ItemKind
    title: str
    status: ItemStatus
    # False while federation is off here or toward the instance, and in the answer of
    # opening an item, when the owner did not answer. Access may come back.
    available: bool
    owner: RemotePerson
    capabilities: list[str]
    # The latest chat of the person with an agent, or the conversation of a channel.
    local_conversation_id: str | None
    # What the person decided for themselves. The owner does not learn about it.
    starred: bool = False
    # Whether custom views start by themselves also where the browser cannot keep them from
    # contacting somebody.
    custom_views_allowed: bool = False
    # What the person and their agents here call an accepted agent, to start a conversation
    # with it. Null for everything else.
    agent_id: str | None = None
    created_at: datetime
    updated_at: datetime


class ItemChoices(BaseModel):
    """What to change of a person's own choices about an item. None leaves one as it is."""

    starred: bool | None = None
    custom_views_allowed: bool | None = None


class IncomingItemPage(BaseModel):
    """Items of one person, the most recently changed first."""

    items: list[IncomingItem]
    pending_count: int
    next_cursor: str | None = None


class FederationBlock(BaseModel):
    """A remote person, or every person of an instance, that a person here blocked."""

    block_id: str
    # Null when the whole instance is blocked.
    person: RemotePerson | None
    instance: str
    created_at: datetime


@dataclass(frozen=True, slots=True)
class ItemReference:
    """Where an accepted item lives, for a feature that uses it as its recipient.

    Get it with :meth:`IncomingItems.resolve` for every request to the owner.
    """

    item_id: str
    origin: InstanceOrigin
    # The origin of this instance.
    here: InstanceOrigin
    resource_type: ResourceType
    remote_id: str
    kind: ItemKind
    # The subject that signs requests to the owner. None for an external agent, which gets no
    # signed requests.
    reader: FederatedHandle | None
    capabilities: frozenset[str]
    # What the owner's A2A API calls the agent, for an item that is one.
    agent_id: str | None = None


class IncomingItems:
    """Receives items, and lets their recipients answer them."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        federation: FederationService,
        people: PeopleDirectory,
        inbox: InboxPublisher,
        chats: ContactChanges,
    ) -> None:
        """``people`` reads the owner's profile once the recipient showed interest."""
        self._session_factory = session_factory
        self._federation = federation
        self._people = people
        self._inbox = inbox
        self._chats = chats

    # --- Arriving changes ---

    async def apply(self, change: RemoteChange) -> None:
        """Store what the owner says about one resource (a ``RemoteChangeHandler``)."""
        await self.receive(change)

    async def receive(self, change: RemoteChange) -> str | None:
        """Do the same and return the ID of the person's item, also when nothing changed.

        None when there is no item, for whatever reason. For handlers that do more with the
        item; what ``RemoteChangeHandler`` asks of a handler holds for them as well.
        """
        assert change.resource is not None and change.recipient_email is not None
        async with self._session_factory() as session:
            outcome, item, notice = await self._receive(
                session, change, change.recipient_email, change.resource
            )
            await session.commit()
        INCOMING_ITEMS.labels(outcome=outcome).inc()
        await self._inbox.publish(notice)
        if item is not None:
            # Also when nothing changed: this may be the repetition after a crash.
            await self._publish_chats([item, *await self._chats_showing(item)])
        return item.item_id if item is not None else None

    async def _receive(
        self,
        session: AsyncSession,
        change: RemoteChange,
        email: str,
        resource: ResourceMetadata,
    ) -> tuple[str, FederationInboundItemRow | None, InboxNotificationRow | None]:
        user = await lock_user(session, email, no_key=True)
        if user is None or not user.is_active:
            return "no_recipient", None, None
        item = await session.scalar(
            select(FederationInboundItemRow)
            .where(
                FederationInboundItemRow.recipient_email == email,
                FederationInboundItemRow.instance_id == change.instance_id,
                FederationInboundItemRow.resource_type == change.resource_type.value,
                FederationInboundItemRow.remote_id == change.resource_id,
            )
            .execution_options(populate_existing=True)
        )
        if item is not None:
            outcome, notice = await self._update(session, item, resource, change.origin)
            return outcome, item, notice
        if resource.status is not ResourceStatus.ACTIVE:
            return "ended_before", None, None
        if resource.kind not in _KINDS.get(change.resource_type, frozenset()):
            return "unknown_kind", None, None
        owner = parse_handle(resource.owner_handle)
        if await self.is_blocked(session, email, change.instance_id, owner.username):
            return "blocked", None, None
        # Under the account's lock, like whoever handled something newer meanwhile.
        if not await is_latest(session, change):
            return "overtaken", None, None
        state = await self._federation.policy.read_in(session)
        accepted = is_trusted(state, change.origin)
        if not accepted and await self._is_full(session, email, change.instance_id):
            await session.execute(
                update(FederationInstanceRow)
                .where(FederationInstanceRow.instance_id == change.instance_id)
                .values(dropped_items=FederationInstanceRow.dropped_items + 1)
            )
            return "over_limit", None, None
        # Not used yet: a refresh of a profile that is known from before would show the
        # sender that this arrived.
        principal = await remember_person(
            session, change.instance_id, owner.username, name=resource.owner_name, used=False
        )
        now = utc_now()
        item = FederationInboundItemRow(
            item_id=f"fit_{uuid.uuid4().hex}",
            recipient_email=email,
            instance_id=change.instance_id,
            kind=resource.kind,
            resource_type=change.resource_type.value,
            remote_id=change.resource_id,
            remote_agent_id=resource.agent_id,
            title=clean_line(resource.title, MAX_TITLE_LENGTH),
            owner_principal_id=principal.principal_id,
            capabilities=sorted(set(resource.capabilities)),
            version=resource.version,
            status="accepted" if accepted else "pending",
            created_at=now,
            updated_at=now,
        )
        session.add(item)
        await session.flush()
        # What ended before the share arrived is no news.
        await _is_new_result(session, item, resource.last_result_at)
        person = to_person(principal, change.origin)
        if accepted:
            await self._open_chat(session, item, person, resource.last_message_at)
        return "received", item, self._stage(session, item, person)

    async def _update(
        self,
        session: AsyncSession,
        item: FederationInboundItemRow,
        resource: ResourceMetadata,
        origin: InstanceOrigin,
    ) -> tuple[str, InboxNotificationRow | None]:
        """Apply newer metadata to an item, under the lock of its recipient."""
        if item.status not in OPEN_STATUSES or resource.version <= item.version:
            return "unchanged", None
        was_accepted = item.status == "accepted"
        item.version = resource.version
        item.updated_at = utc_now()
        if resource.status is not ResourceStatus.ACTIVE:
            # The title stays what it was. What the owner calls it now is not ours to know.
            item.status = resource.status.value
            if not was_accepted:
                if item.answered_at is None:
                    # Otherwise an instance could cause any number of notices, by withdrawing
                    # a share and sending the next one.
                    item.place_until = as_utc(item.created_at) + _PLACE_LIFETIME
                return "ended", None
            principal = await session.get(FederatedPrincipalRow, item.owner_principal_id)
            assert principal is not None
            return "ended", self._stage(session, item, to_person(principal, origin))
        item.title = clean_line(resource.title, MAX_TITLE_LENGTH) or item.title
        news: Literal["role", "result"] | None = None
        if item.kind == "project":
            if await _is_new_result(session, item, resource.last_result_at):
                news = "result"
            if item.capabilities != sorted(set(resource.capabilities)):
                news = "role"
        item.capabilities = sorted(set(resource.capabilities))
        item.remote_agent_id = resource.agent_id or item.remote_agent_id
        if item.kind == "channel" and item.local_conversation_id is not None:
            await self._update_chat(session, item, resource.last_message_at)
        if news is None or not was_accepted:
            return "updated", None
        principal = await session.get(FederatedPrincipalRow, item.owner_principal_id)
        assert principal is not None
        return "updated", self._stage(session, item, to_person(principal, origin), news)

    # --- Chats ---

    async def _open_chat(
        self,
        session: AsyncSession,
        item: FederationInboundItemRow,
        owner: RemotePerson,
        last_message_at: datetime | None = None,
    ) -> None:
        """Give an accepted chat its place in the person's chat list."""
        if item.kind != "channel" or item.local_conversation_id is not None:
            return
        chat = await create_conversation(
            session,
            item.recipient_email,
            REMOTE_CONTACT_AGENT_ID,
            "web",
            context_ref=item.item_id,
            title=item.title,
            title_source=_CHAT_TITLE_SOURCE,
            context_data={
                # What makes a conversation a contact chat, everywhere.
                "app_contact_binding_id": item.item_id,
                "federated_item_id": item.item_id,
                "remote_person": {
                    "name": owner.display_name,
                    "handle": owner.handle,
                    "instance": owner.instance,
                },
                "last_message_at": _iso(last_message_at),
            },
        )
        item.local_conversation_id = chat.conversation_id
        await touch_sidebar_metadata_revision(session, item.recipient_email)

    async def _update_chat(
        self,
        session: AsyncSession,
        item: FederationInboundItemRow,
        last_message_at: datetime | None,
    ) -> None:
        chat = await session.get(Conversation, item.local_conversation_id)
        if chat is None:
            return
        now = utc_now()
        if chat.title_source == _CHAT_TITLE_SOURCE:
            chat.title = item.title
        context = chat.context_data or {}
        if last_message_at is not None and context.get("last_message_at") != _iso(last_message_at):
            chat.context_data = {**context, "last_message_at": _iso(last_message_at)}
            # By our clock, or a message could look older than the last visit.
            chat.last_message_at = now
        chat.updated_at = now

    async def _chats_showing(
        self, item: FederationInboundItemRow
    ) -> Sequence[FederationInboundItemRow]:
        """Return the chats in which a document can appear: those with its owner.

        It opens through its own item, which can arrive after the message.
        """
        if item.kind != "document":
            return ()
        async with self._session_factory() as session:
            chats = await session.scalars(
                select(FederationInboundItemRow).where(
                    FederationInboundItemRow.recipient_email == item.recipient_email,
                    FederationInboundItemRow.owner_principal_id == item.owner_principal_id,
                    FederationInboundItemRow.resource_type == ResourceType.CHANNEL.value,
                    FederationInboundItemRow.status == "accepted",
                )
            )
            return chats.all()

    async def _publish_chats(self, items: Collection[FederationInboundItemRow]) -> None:
        """Refresh the chats behind items after the commit."""
        for item in items:
            if item.local_conversation_id is not None:
                await self._chats.publish(item.local_conversation_id, item.recipient_email)

    async def note_activity(self, origin: InstanceOrigin, username: str, remote_id: str) -> None:
        """Refresh an open chat, because its agent works (an ``ActivityHandler``)."""
        async with self._session_factory() as session:
            item = await session.scalar(
                select(FederationInboundItemRow)
                .join(FederationInstanceRow)
                .join(User, User.email == FederationInboundItemRow.recipient_email)
                .where(
                    FederationInstanceRow.origin == origin,
                    FederationInboundItemRow.resource_type == ResourceType.CHANNEL.value,
                    FederationInboundItemRow.remote_id == remote_id,
                    FederationInboundItemRow.status == "accepted",
                    User.username == username,
                )
            )
        if item is not None:
            await self._publish_chats([item])

    def _stage(
        self,
        session: AsyncSession,
        item: FederationInboundItemRow,
        owner: RemotePerson,
        news: Literal["role", "result"] | None = None,
    ) -> InboxNotificationRow | None:
        what = f"{item.kind} “{item.title}”" if item.title else item.kind
        who = f"{owner.display_name} ({owner.handle})"
        href = _ITEMS_HREF
        if item.kind == "project" and item.status == "accepted":
            href = f"/projects/{item.item_id}"
        if news == "role":
            kind, title = "share.updated", "Your role changed"
            role = "member" if "member" in item.capabilities else "viewer"
            body = f"{who} made you a {role} of the {what} via {owner.instance}."
        elif news == "result":
            kind, title = "project.result", "A task is done"
            body = f"A task of the {what} on {owner.instance} is done."
            href = f"{href}?tab=tasks"
        elif item.status in OPEN_STATUSES and item.kind == "channel":
            kind, title = "channel.received", "New conversation"
            body = f"{who} started a conversation with you via {owner.instance}."
            if item.local_conversation_id is not None:
                href = f"/chat/{item.local_conversation_id}"
        elif item.status in OPEN_STATUSES:
            kind, title = "share.received", f"{item.kind.capitalize()} shared with you"
            body = f"{who} shared the {what} via {owner.instance}."
        elif item.status == "revoked":
            kind, title = "share.revoked", "No longer shared with you"
            body = f"{who} stopped sharing the {what} via {owner.instance}."
        else:
            return None
        return stage_notification(
            session,
            user_email=item.recipient_email,
            kind=f"federation.{kind}",
            title=title,
            body=body,
            href=href,
        )

    async def _is_full(self, session: AsyncSession, email: str, instance_id: str) -> bool:
        item = FederationInboundItemRow
        places, from_instance = (
            await session.execute(
                select(func.count(), func.count().filter(item.instance_id == instance_id)).where(
                    item.recipient_email == email,
                    or_(item.status == "pending", item.place_until > utc_now()),
                )
            )
        ).one()
        return bool(places >= MAX_PENDING or from_instance >= MAX_PENDING_PER_INSTANCE)

    # --- For the recipient ---

    async def list_items(
        self,
        email: str,
        *,
        statuses: Collection[ItemStatus] = OPEN_STATUSES,
        kind: ItemKind | None = None,
        query: str = "",
        starred: bool | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> IncomingItemPage:
        """List a person's items. ``cursor`` is the ``next_cursor`` of the page before.

        ``query`` looks only into titles, because nothing else of an item is here.
        """
        limit = max(1, min(limit, MAX_LISTED))
        item = FederationInboundItemRow
        where: list[ColumnElement[bool]] = [
            item.recipient_email == email,
            item.status.in_(statuses),
        ]
        if kind is not None:
            where.append(item.kind == kind)
        if query.strip():
            where.append(item.title.icontains(query.strip(), autoescape=True))
        if starred is not None:
            where.append(item.starred.is_(starred))
        if cursor is not None:
            changed_at, item_id = _parse_cursor(cursor)
            where.append(
                or_(
                    item.updated_at < changed_at,
                    and_(item.updated_at == changed_at, item.item_id < item_id),
                )
            )
        async with self._session_factory() as session:
            state = await self._federation.policy.read_in(session)
            rows = (
                await session.execute(
                    _with_owner()
                    .where(*where)
                    .order_by(item.updated_at.desc(), item.item_id.desc())
                    .limit(limit + 1)
                )
            ).all()
            pending = await session.scalar(
                select(func.count()).where(item.recipient_email == email, item.status == "pending")
            )
        page = rows[:limit]
        return IncomingItemPage(
            items=[_view(row[0], row[1], row[2], state) for row in page],
            pending_count=pending or 0,
            next_cursor=_cursor(page[-1][0]) if len(rows) > limit else None,
        )

    async def get(self, email: str, item_id: str) -> IncomingItem:
        """Return an item as it is stored here. Nobody elsewhere notices."""
        async with self._session_factory() as session:
            row = (
                await session.execute(
                    _with_owner().where(
                        FederationInboundItemRow.item_id == item_id,
                        FederationInboundItemRow.recipient_email == email,
                    )
                )
            ).one_or_none()
            if row is None:
                raise _unknown_item()
            state = await self._federation.policy.read_in(session)
        return _view(row[0], row[1], row[2], state)

    async def open(self, email: str, item_id: str) -> IncomingItem:
        """Read an item's current state from its owner, because the person looks at it.

        From here on the other instance knows that this person exists. An invitation to a
        chat is not asked about: it shows all there is, and accepting it is the first sign.
        """
        async with self._session_factory() as session:
            item, origin = await self._locked(session, email, item_id)
            state = await self._federation.policy.read_in(session)
            runtime = self._federation.runtime
            username = ""
            reachable = (
                state.active_toward(origin)
                and item.status in OPEN_STATUSES
                and not (item.kind == "channel" and item.status == "pending")
            )
            if reachable:
                username = await self._answer(session, item)
                await _touch_owner(session, item)
            await session.commit()
        if runtime is None or not reachable:
            return await self.get(email, item_id)
        try:
            resource = await read_metadata(
                runtime.client,
                origin,
                ResourceType(item.resource_type),
                item.remote_id,
                reader=FederatedHandle(username, origin_authority(runtime.local.origin)),
            )
        except MetadataUnavailableError:
            return (await self.get(email, item_id)).model_copy(update={"available": False})
        await self._people.meet(item.owner_principal_id)
        async with self._session_factory() as session:
            item, origin = await self._locked(session, email, item_id)
            _, notice = await self._update(session, item, resource, origin)
            await session.commit()
        await self._inbox.publish(notice)
        await self._publish_chats([item])
        return await self.get(email, item_id)

    async def accept(self, email: str, item_id: str) -> IncomingItem:
        """Accept a waiting item. Accepting it again changes nothing."""
        async with self._session_factory() as session:
            item, origin = await self._locked(session, email, item_id)
            if item.status not in OPEN_STATUSES:
                raise _ended()
            if not (await self._federation.policy.read_in(session)).active_toward(origin):
                raise FederationSharingError(
                    409,
                    "federation_inactive",
                    "This instance is not available at the moment. Try again later.",
                )
            await self._answer(session, item)
            await _touch_owner(session, item)
            if item.status == "pending":
                item.status = "accepted"
                item.updated_at = utc_now()
                principal = await session.get(FederatedPrincipalRow, item.owner_principal_id)
                assert principal is not None
                await self._open_chat(session, item, to_person(principal, origin))
            await session.commit()
        await self._publish_chats([item])
        await self._people.meet(item.owner_principal_id)
        return await self.get(email, item_id)

    async def decline(
        self, email: str, item_id: str, *, block: BlockTarget | None = None
    ) -> IncomingItem:
        """Decline an item, also one accepted before, and block who sent it if wanted.

        Applies here at once. The owner is told as soon as their instance can be reached.
        Declining an item that ended already changes nothing.
        """
        async with self._session_factory() as session:
            item, _ = await self._locked(session, email, item_id)
            declined = await self._decline(session, email, [item])
            if block is not None:
                _, others = await self._block(
                    session,
                    email,
                    principal_id=item.owner_principal_id if block == "person" else None,
                    instance_id=item.instance_id if block == "instance" else None,
                )
                declined += others
            await session.commit()
        await self._publish_chats(declined)
        return await self.get(email, item_id)

    async def choose(self, email: str, item_id: str, choices: ItemChoices) -> IncomingItem:
        """Store what a person decided about an accepted item for themselves."""
        async with self._session_factory() as session:
            item, _ = await self._locked(session, email, item_id)
            if item.status != "accepted":
                raise (
                    _ended()
                    if item.status not in OPEN_STATUSES
                    else FederationSharingError(409, "not_accepted", "Accept this first.")
                )
            for name, value in choices.model_dump(exclude_none=True).items():
                setattr(item, name, value)
            await session.commit()
        return await self.get(email, item_id)

    async def resolve(
        self, email: str, item_id: str, *, ended: bool = False
    ) -> ItemReference | None:
        """Return where an accepted item lives, or None when the person may not use it now.

        For the features behind an item. The owner still decides about every request.
        ``ended`` also finds one whose access ended, to take back what the person left there.
        """
        usable = ("accepted", "declined", "revoked", "ended") if ended else ("accepted",)
        async with self._session_factory() as session:
            row = (
                await session.execute(
                    select(FederationInboundItemRow, FederationInstanceRow.origin, User.username)
                    .join(FederationInstanceRow)
                    .join(User, User.email == FederationInboundItemRow.recipient_email)
                    .where(
                        FederationInboundItemRow.item_id == item_id,
                        FederationInboundItemRow.recipient_email == email,
                        FederationInboundItemRow.status.in_(usable),
                        User.is_active.is_(True),
                    )
                )
            ).one_or_none()
            state = await self._federation.policy.read_in(session)
        runtime = self._federation.runtime
        if row is None or runtime is None:
            return None
        item, origin, username = row[0], InstanceOrigin(row[1]), row[2]
        if not state.active_toward(origin):
            return None
        if item.answered_at is None and item.status == "accepted":
            # It came from a trusted instance and nobody opened it yet.
            async with self._session_factory() as session:
                item, _ = await self._locked(session, email, item_id)
                username = await self._answer(session, item)
                await session.commit()
        return ItemReference(
            item_id=item.item_id,
            origin=origin,
            here=runtime.local.origin,
            resource_type=ResourceType(item.resource_type),
            remote_id=item.remote_id,
            kind=cast(ItemKind, item.kind),
            reader=FederatedHandle(username, origin_authority(runtime.local.origin)),
            capabilities=frozenset(item.capabilities),
            agent_id=item.remote_agent_id,
        )

    async def _locked(
        self, session: AsyncSession, email: str, item_id: str
    ) -> tuple[FederationInboundItemRow, InstanceOrigin]:
        """Return a person's item, under the lock that every change of it takes."""
        user = await lock_user(session, email, no_key=True)
        if user is None or not user.is_active:
            raise _unknown_item()
        row = (
            await session.execute(
                select(FederationInboundItemRow, FederationInstanceRow.origin)
                .join(FederationInstanceRow)
                .where(
                    FederationInboundItemRow.item_id == item_id,
                    FederationInboundItemRow.recipient_email == email,
                )
                .execution_options(populate_existing=True)
            )
        ).one_or_none()
        if row is None:
            raise _unknown_item()
        return row[0], InstanceOrigin(row[1])

    async def _answer(self, session: AsyncSession, item: FederationInboundItemRow) -> str:
        """Record that the person reacted, and return the name that is fixed by it."""
        if item.answered_at is None:
            item.answered_at = utc_now()
        return await lock_username(session, item.recipient_email)

    async def _decline(
        self, session: AsyncSession, email: str, items: Collection[FederationInboundItemRow]
    ) -> list[FederationInboundItemRow]:
        declined = [item for item in items if item.status in OPEN_STATUSES]
        for item in declined:
            username = await self._answer(session, item)
            item.status = "declined"
            item.updated_at = utc_now()
            await enqueue_decline(
                session,
                instance_id=item.instance_id,
                resource_type=ResourceType(item.resource_type),
                resource_id=item.remote_id,
                username=username,
            )
        return declined

    # --- Blocks ---

    async def is_blocked(
        self, session: AsyncSession, email: str, instance_id: str, username: str
    ) -> bool:
        """Tell whether a person here blocked someone on an instance, or all of it."""
        block = FederationUserBlockRow
        return bool(
            await session.scalar(
                select(
                    exists().where(
                        block.user_email == email,
                        or_(
                            block.instance_id == instance_id,
                            block.principal_id.in_(
                                select(FederatedPrincipalRow.principal_id).where(
                                    FederatedPrincipalRow.instance_id == instance_id,
                                    FederatedPrincipalRow.username == username,
                                )
                            ),
                        ),
                    )
                )
            )
        )

    async def list_blocks(self, email: str) -> list[FederationBlock]:
        """List whom a person blocked, the newest first."""
        async with self._session_factory() as session:
            rows = await session.execute(
                _blocks()
                .where(FederationUserBlockRow.user_email == email)
                .order_by(FederationUserBlockRow.created_at.desc(), FederationUserBlockRow.block_id)
            )
            return [_block_view(*row) for row in rows.tuples()]

    async def block(self, email: str, target: str) -> FederationBlock:
        """Block a person (``@user@host``) or an instance (``https://host`` or ``host``).

        Declines everything open that came from there, so the owners see ordinary
        declines. Only for instances that this one had contact with, because no other can
        send anything yet.
        """
        handle, origin = _parse_target(target)
        runtime = self._federation.runtime
        if runtime is not None and origin == runtime.local.origin:
            raise FederationSharingError(
                422, "validation_error", "This is a person or instance here, not another one."
            )
        async with self._session_factory() as session:
            user = await lock_user(session, email, no_key=True)
            if user is None or not user.is_active:
                raise FederationSharingError(404, "not_found", "User not found.")
            instance_id = await session.scalar(
                select(FederationInstanceRow.instance_id).where(
                    FederationInstanceRow.origin == origin
                )
            )
            if instance_id is None:
                raise FederationSharingError(
                    404, "not_found", "There was no contact with this instance yet."
                )
            principal_id = None
            if handle is not None:
                # A block is no use of the profile, and must not cause another read of it.
                principal = await remember_person(session, instance_id, handle.username, used=False)
                principal_id = principal.principal_id
            block_id, declined = await self._block(
                session,
                email,
                principal_id=principal_id,
                instance_id=instance_id if handle is None else None,
            )
            await session.commit()
            row = (
                await session.execute(_blocks().where(FederationUserBlockRow.block_id == block_id))
            ).one()
        await self._publish_chats(declined)
        return _block_view(*row.tuple())

    async def unblock(self, email: str, block_id: str) -> None:
        """Remove a block. What it declined does not come back."""
        async with self._session_factory() as session:
            await lock_user(session, email, no_key=True)
            result = await session.execute(
                delete(FederationUserBlockRow).where(
                    FederationUserBlockRow.block_id == block_id,
                    FederationUserBlockRow.user_email == email,
                )
            )
            await session.commit()
        if not affected_rows(result):
            raise FederationSharingError(404, "not_found", "This block does not exist.")

    async def _block(
        self,
        session: AsyncSession,
        email: str,
        *,
        principal_id: str | None,
        instance_id: str | None,
    ) -> tuple[str, list[FederationInboundItemRow]]:
        """Store a block and decline what it covers, and return both.

        The ID is the one of an older block if there is one.
        """
        block = FederationUserBlockRow
        item = FederationInboundItemRow
        await session.execute(
            dialect_insert(session, block)
            .values(
                block_id=f"fbl_{uuid.uuid4().hex}",
                user_email=email,
                principal_id=principal_id,
                instance_id=instance_id,
                created_at=utc_now(),
            )
            .on_conflict_do_nothing()
        )
        if principal_id is not None:
            stored, covered = block.principal_id == principal_id, item.owner_principal_id
            covers = covered == principal_id
        else:
            stored, covers = block.instance_id == instance_id, item.instance_id == instance_id
        items = await session.scalars(
            select(item)
            .where(item.recipient_email == email, item.status.in_(OPEN_STATUSES), covers)
            .order_by(item.item_id)
            .execution_options(populate_existing=True)
        )
        declined = await self._decline(session, email, items.all())
        block_id = await session.scalar(
            select(block.block_id).where(block.user_email == email, stored)
        )
        return cast(str, block_id), declined

    # --- Retention ---

    async def remove_ended(self) -> int:
        """Delete items that their owners ended 30 days ago.

        Only their owners could make any number of them. Declined items stay: the owner
        may not know about it yet, and then the item could come back. So do items with a
        conversation here.
        """
        async with self._session_factory() as session:
            result = await session.execute(
                delete(FederationInboundItemRow)
                .where(
                    FederationInboundItemRow.status.in_(("revoked", "ended")),
                    FederationInboundItemRow.updated_at < utc_now() - _ENDED_ITEM_LIFETIME,
                    FederationInboundItemRow.local_conversation_id.is_(None),
                    ~exists().where(A2ARemoteTaskRow.item_id == FederationInboundItemRow.item_id),
                )
                .execution_options(synchronize_session=False)
            )
            await session.commit()
        return affected_rows(result)


async def decline_items_of_deleted_user(session: AsyncSession, user: User) -> None:
    """Tell the owners of what a person used that nobody uses it any more. Never commits.

    Without it the grants would wait for whoever gets the username next. Owners of items
    that the person never reacted to are not told, because they must not learn of them.
    """
    items = await session.scalars(
        select(FederationInboundItemRow)
        .where(
            FederationInboundItemRow.recipient_email == user.email,
            FederationInboundItemRow.status.in_(OPEN_STATUSES),
            FederationInboundItemRow.answered_at.is_not(None),
        )
        .order_by(FederationInboundItemRow.item_id)
    )
    for item in items.all():
        assert user.username is not None  # Fixed when they first reacted.
        await enqueue_decline(
            session,
            instance_id=item.instance_id,
            resource_type=ResourceType(item.resource_type),
            resource_id=item.remote_id,
            username=user.username,
        )


async def _touch_owner(session: AsyncSession, item: FederationInboundItemRow) -> None:
    """Keep the profile of somebody whose items are used current."""
    await session.execute(
        update(FederatedPrincipalRow)
        .where(FederatedPrincipalRow.principal_id == item.owner_principal_id)
        .values(last_used_at=utc_now())
        .execution_options(synchronize_session=False)
    )


def is_trusted(state: FederationState, origin: InstanceOrigin) -> bool:
    """Tell whether items from an instance need no acceptance."""
    return state.mode is FederationMode.ALLOWLIST or origin in state.trusted


def _with_owner() -> Any:
    return (
        select(FederationInboundItemRow, FederatedPrincipalRow, FederationInstanceRow.origin)
        .join(
            FederatedPrincipalRow,
            FederatedPrincipalRow.principal_id == FederationInboundItemRow.owner_principal_id,
        )
        .join(
            FederationInstanceRow,
            FederationInstanceRow.instance_id == FederationInboundItemRow.instance_id,
        )
    )


def _view(
    item: FederationInboundItemRow,
    principal: FederatedPrincipalRow,
    origin: str,
    state: FederationState,
) -> IncomingItem:
    return IncomingItem(
        item_id=item.item_id,
        kind=cast(ItemKind, item.kind),
        title=item.title,
        status=cast(ItemStatus, item.status),
        available=item.status in OPEN_STATUSES and state.active_toward(InstanceOrigin(origin)),
        owner=to_person(principal, origin),
        capabilities=item.capabilities,
        local_conversation_id=item.local_conversation_id,
        starred=item.starred,
        custom_views_allowed=item.custom_views_allowed,
        agent_id=remote_agent_alias(item.item_id)
        if item.kind == "agent" and item.status == "accepted" and item.remote_agent_id
        else None,
        created_at=as_utc(item.created_at),
        updated_at=as_utc(item.updated_at),
    )


async def _is_new_result(
    session: AsyncSession, item: FederationInboundItemRow, ended_at: datetime | None
) -> bool:
    """Note when the last task of a project ended, and return whether that is later than known."""
    if item.kind != "project" or ended_at is None:
        return False
    # No chat or document has an empty ID.
    mark = await session.get(FederationProjectMarkRow, (item.item_id, ""))
    if mark is None:
        session.add(FederationProjectMarkRow(item_id=item.item_id, remote_id="", read_at=ended_at))
        return True
    if mark.read_at is not None and as_utc(mark.read_at) >= ended_at:
        return False
    mark.read_at = ended_at
    return True


def _blocks() -> Any:
    return (
        select(FederationUserBlockRow, FederatedPrincipalRow, FederationInstanceRow.origin)
        .outerjoin(
            FederatedPrincipalRow,
            FederatedPrincipalRow.principal_id == FederationUserBlockRow.principal_id,
        )
        .join(
            FederationInstanceRow,
            FederationInstanceRow.instance_id
            == func.coalesce(FederationUserBlockRow.instance_id, FederatedPrincipalRow.instance_id),
        )
    )


def _block_view(
    block: FederationUserBlockRow, principal: FederatedPrincipalRow | None, origin: str
) -> FederationBlock:
    return FederationBlock(
        block_id=block.block_id,
        person=None if principal is None else to_person(principal, origin),
        instance=origin_authority(InstanceOrigin(origin)),
        created_at=as_utc(block.created_at),
    )


def _parse_target(target: str) -> tuple[FederatedHandle | None, InstanceOrigin]:
    target = target.strip()
    try:
        if "@" in target:
            handle = parse_handle(target)
            return handle, handle_origin(handle)
        return None, canonicalize_origin(target if "://" in target else f"https://{target}")
    except InvalidIdentityError:
        raise FederationSharingError(
            422,
            "validation_error",
            "Name a person as @user@host, or an instance as https://host.",
        ) from None


def _iso(value: datetime | None) -> str | None:
    return None if value is None else as_utc(value).isoformat()


def _cursor(item: FederationInboundItemRow) -> str:
    return f"{as_utc(item.updated_at).isoformat()}|{item.item_id}"


def _parse_cursor(cursor: str) -> tuple[datetime, str]:
    changed_at, _, item_id = cursor.partition("|")
    try:
        return as_utc(datetime.fromisoformat(changed_at)), item_id
    except ValueError:
        raise FederationSharingError(
            422, "validation_error", "The cursor is not from this list."
        ) from None


def _unknown_item() -> FederationSharingError:
    return FederationSharingError(404, "not_found", "This item does not exist.")


def _ended() -> FederationSharingError:
    return FederationSharingError(409, "item_ended", "This is not shared with you any more.")
