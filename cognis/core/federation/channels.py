"""Managed chats with people on other instances, on the owner's side (spec section 9).

The chat itself is a managed channel like any other: :mod:`cognis.channels.managed` owns its
lifecycle and :mod:`cognis.channels.app_contact` what its participant sees and does. This
module answers whether the remote person may use a chat now, and tells their instance when
something changed.

``federation_version`` counts what the person can see. It is 0 until the first message is
published, and until then nobody is told anything about the chat. A finished chat stays
readable until it expires; every other end is final at once (``federation_ended_at``).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import uuid
from collections.abc import Collection, Sequence
from datetime import UTC, datetime
from typing import TYPE_CHECKING

from sqlalchemy import and_, exists, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.channels.bindings import managed_contact_title
from cognis.channels.constants import FEDERATED_CHANNEL
from cognis.core.federation.access import SharedType
from cognis.core.federation.channel_api import (
    ACTIVITY_INTERVAL_SECONDS,
    MAX_ACTIVITY,
    MAX_SHOWN_CONTENT_BYTES,
    MAX_SHOWN_MESSAGES,
    ChannelActivity,
    ChannelAttachment,
    ChannelDocument,
    ChannelMessage,
    ChannelQueuedMessage,
    ChannelView,
)
from cognis.core.federation.documents import document_resource
from cognis.core.federation.errors import FederationSharingError
from cognis.core.federation.events import (
    EVENTS_PATH,
    EventKind,
    FederationEvent,
    ResourceMetadata,
    ResourceStatus,
    ResourceType,
)
from cognis.core.federation.grants import GrantService
from cognis.core.federation.identity import (
    FederatedHandle,
    InstanceOrigin,
    handle_origin,
    origin_authority,
    parse_handle,
)
from cognis.core.federation.instances import utc_now
from cognis.core.federation.outbox import OutboundEvent, enqueue_events
from cognis.core.federation.profiles import LocalProfiles, public_name
from cognis.core.federation.service import FederationService
from cognis.core.federation.text import MAX_NAME_LENGTH, MAX_TITLE_LENGTH, clean_line
from cognis.core.federation.tokens import INSTANCE_SUBJECT
from cognis.core.federation.transport import FederationUnreachableError
from cognis.logging import get_logger
from cognis.store.federation_models import (
    FederatedPrincipalRow,
    FederationGrantRow,
    FederationInstanceRow,
    FederationOutboxRow,
)
from cognis.store.models import (
    Agent,
    AppChannelDeliveryRow,
    ArtifactRecordRow,
    ChannelDeliveryOutboxRow,
    ManagedChannelBinding,
    ManagedConversationLink,
    User,
)
from cognis.store.usernames import lock_username

if TYPE_CHECKING:
    from cognis.channels.contact_views import AppContactMessage, AppContactView
    from cognis.core.document_people import DocumentPeople

logger = get_logger(__name__)

CHANNEL_KIND = "channel"
# The one capability of a chat: the person can answer now.
REPLY = "reply"
_MAX_ANSWER_BYTES = 4 * 1024


def _utc(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def remote_person_can_read(binding: ManagedChannelBinding) -> bool:
    """Tell whether the remote participant may use the chat now, at least to read it.

    Asked for every request. It does not depend on ``federation_ended_at`` alone, so an end
    that nobody recorded for the person yet, such as the expiry, holds as well.
    """
    return (
        binding.channel_type == FEDERATED_CHANNEL
        and binding.federation_version > 0
        and binding.federation_ended_at is None
        and (binding.active_route_key is not None or binding.state == "completed")
        and _utc(binding.expires_at) > utc_now()
    )


async def record_channel_change(
    session: AsyncSession, binding: ManagedChannelBinding, *, end: bool = False
) -> None:
    """Tell the remote participant's instance, with the caller's commit, that a chat changed.

    Call it under the binding's row lock, after the change. Does nothing for a chat with
    somebody here, and announces nothing before the first message is published. ``end`` also
    closes a finished chat for reading. Never commits.
    """
    if binding.channel_type != FEDERATED_CHANNEL or binding.federation_ended_at is not None:
        return
    if end or not remote_person_can_read(binding):
        binding.federation_ended_at = utc_now()
    if binding.federation_version == 0:
        return
    binding.federation_version += 1
    await _announce(session, binding)


async def end_remote_reading(session: AsyncSession, link_id: str) -> None:
    """Close a chat that its owner closed for reading, also when the agent finished it before.

    Does nothing for a chat with somebody here. Never commits.
    """
    binding = await session.scalar(
        select(ManagedChannelBinding)
        .where(
            ManagedChannelBinding.link_id == link_id,
            ManagedChannelBinding.channel_type == FEDERATED_CHANNEL,
        )
        .with_for_update()
    )
    if binding is not None:
        await record_channel_change(session, binding, end=True)


async def publish_to_remote_person(
    session: AsyncSession, binding: ManagedChannelBinding, projection: AppChannelDeliveryRow
) -> None:
    """Make a message readable for the remote participant and tell their instance.

    Both happen with the caller's commit, under the binding's row lock. Never commits.
    """
    projection.published_at = utc_now()
    session.add(projection)
    binding.federation_version += 1
    await session.flush()
    await _announce(session, binding)


async def _announce(session: AsyncSession, binding: ManagedChannelBinding) -> None:
    person = await remote_person(session, binding.chat_id)
    if person is None:
        return
    await enqueue_events(
        session,
        [
            OutboundEvent(
                instance_id=person.instance_id,
                kind=EventKind.RESOURCE_UPDATED,
                resource_type=ResourceType.CHANNEL,
                resource_id=binding.binding_id,
                recipient=person.username,
                version=binding.federation_version,
            )
        ],
    )


def remote_access(binding: ManagedChannelBinding) -> dict[str, object]:
    """Describe for the owner's agent what the person at the other end has of a chat."""
    if binding.federation_version == 0:
        access = "nothing_sent"
    else:
        access = "readable" if remote_person_can_read(binding) else "ended"
    return {
        "access": access,
        # False while their Cognis did not ask for the newest change.
        "instance_notified": binding.federation_version > 0
        and binding.federation_notified_version >= binding.federation_version,
    }


async def remote_person(session: AsyncSession, address: str) -> FederatedPrincipalRow | None:
    """Return the stored person whom the address of a chat's participant names."""
    username, _, authority = address.removeprefix("@").partition("@")
    person: FederatedPrincipalRow | None = await session.scalar(
        select(FederatedPrincipalRow)
        .join(FederationInstanceRow)
        .where(
            FederatedPrincipalRow.username == username,
            # Both parts are canonical in a stored address.
            FederationInstanceRow.origin == f"https://{authority}",
        )
    )
    return person


async def document_grant_ids(
    session: AsyncSession, person_id: str, documents: Collection[tuple[str, str]]
) -> dict[tuple[str, str], str]:
    """Return the active grant of each ``(kind, lineage ID)`` that this person can open."""
    if not documents:
        return {}
    rows = await session.execute(
        select(
            FederationGrantRow.document_kind,
            FederationGrantRow.resource_id,
            FederationGrantRow.grant_id,
        )
        .where(
            FederationGrantRow.principal_id == person_id,
            FederationGrantRow.status == ResourceStatus.ACTIVE.value,
            FederationGrantRow.resource_type == SharedType.DOCUMENT.value,
            FederationGrantRow.resource_id.in_({lineage for _, lineage in documents}),
        )
        .order_by(FederationGrantRow.created_at.desc())
    )
    return {
        (kind, lineage): grant_id for kind, lineage, grant_id in rows.tuples() if kind is not None
    }


class RemoteChannels:
    """Answers other instances about chats, and tells them what happens in between."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        federation: FederationService,
        grants: GrantService,
        profiles: LocalProfiles,
    ) -> None:
        """Registers nothing; the composition does."""
        self._session_factory = session_factory
        self._federation = federation
        self._grants = grants
        self._profiles = profiles
        self._documents: DocumentPeople | None = None

    def share_documents_with(self, documents: DocumentPeople) -> None:
        """Set who shares the documents that messages bring. It is built on this package."""
        self._documents = documents

    async def read(
        self, origin: InstanceOrigin, username: str, binding_id: str
    ) -> ResourceMetadata | None:
        """Tell a remote person the state of their chat (a ``ResourceReader``).

        None for a chat that is not theirs or was never announced, and also while its owner
        is disabled: that can end, so the other side keeps what it has.

        With this answer the other instance knows the chat. The first one that shows it live
        also shares the documents that its messages brought. A chat that ended before leaves
        neither itself nor a document there.
        """
        runtime = self._federation.runtime
        if runtime is None:
            return None
        address = str(FederatedHandle(username, origin_authority(origin)))
        async with self._session_factory() as session:
            owner_email = await session.scalar(
                select(ManagedChannelBinding.user_email).where(
                    ManagedChannelBinding.binding_id == binding_id,
                    ManagedChannelBinding.channel_type == FEDERATED_CHANNEL,
                    ManagedChannelBinding.chat_id == address,
                    ManagedChannelBinding.federation_version > 0,
                )
            )
            if owner_email is None:
                return None
            # Start again with the locks: account, chat, documents.
            await session.rollback()
            try:
                owner_username = await lock_username(session, owner_email)
            except LookupError:
                return None  # The account was deleted at this moment.
            binding = await session.get(ManagedChannelBinding, binding_id, with_for_update=True)
            owner = await session.get(User, owner_email)
            if binding is None or owner is None:
                return None
            version, title, name, last_message_at = binding.federation_version, "", "", None
            readable = remote_person_can_read(binding)
            if readable:
                if not owner.is_active:
                    return None
                name = public_name(owner)
                agent_name, last_message_at = (
                    await session.execute(
                        select(
                            func.max(AppChannelDeliveryRow.sender_agent_name),
                            func.max(AppChannelDeliveryRow.published_at),
                        ).where(AppChannelDeliveryRow.binding_id == binding_id)
                    )
                ).one()
                title = await managed_contact_title(session, binding, agent_name or "Agent")
                if binding.federation_notified_version == 0:
                    await self._share_documents(session, binding)
            elif binding.federation_ended_at is None:
                # Nothing was written when the time ran out, so it counts as one more change.
                version += 1
            await session.execute(
                update(ManagedChannelBinding)
                .where(
                    ManagedChannelBinding.binding_id == binding_id,
                    ManagedChannelBinding.federation_notified_version < version,
                )
                .values(
                    federation_notified_version=version,
                    updated_at=ManagedChannelBinding.updated_at,
                )
                .execution_options(synchronize_session=False)
            )
            await session.commit()
        return ResourceMetadata(
            status=ResourceStatus.ACTIVE if readable else ResourceStatus.ENDED,
            version=version,
            kind=CHANNEL_KIND,
            title=clean_line(title, MAX_TITLE_LENGTH),
            owner_handle=str(
                FederatedHandle(owner_username, origin_authority(runtime.local.origin))
            ),
            owner_name=name,
            capabilities=[REPLY] if readable and binding.active_route_key is not None else [],
            last_message_at=None if last_message_at is None else _utc(last_message_at),
        )

    async def _share_documents(self, session: AsyncSession, binding: ManagedChannelBinding) -> None:
        messages = await session.execute(
            select(ChannelDeliveryOutboxRow.delivery_id, ChannelDeliveryOutboxRow.attachments_json)
            .join(AppChannelDeliveryRow)
            .where(AppChannelDeliveryRow.binding_id == binding.binding_id)
            .order_by(AppChannelDeliveryRow.published_at)
        )
        sent = {delivery_id: files for delivery_id, files in messages.tuples() if files}
        person = await remote_person(session, binding.chat_id)
        if not sent or person is None:
            return
        assert self._documents is not None
        agent_id = await session.scalar(
            select(ManagedConversationLink.target_agent_id).where(
                ManagedConversationLink.link_id == binding.link_id
            )
        )
        # Lock all of them before the first grant. Who may not have one is decided below.
        await self._documents.refuses_remote(
            session,
            binding.user_email,
            person.principal_id,
            [attachment for files in sent.values() for attachment in files],
        )
        for delivery_id, files in sent.items():
            for attachment in files:
                try:
                    async with session.begin_nested():
                        await self._documents.grant_remote_on_send(
                            session,
                            owner_email=binding.user_email,
                            agent_id=agent_id,
                            target_ref=person.principal_id,
                            sent={delivery_id: [attachment]},
                        )
                except FederationSharingError as exc:
                    if exc.code != "not_found":
                        raise  # The other instance asks again.
                    # Deleted since. The chat shows it as not available.
                    logger.info(
                        "A document of a chat with another instance is gone",
                        extra={"extra_data": {"delivery_id": delivery_id}},
                    )

    async def describe(
        self, view: AppContactView, activity: Sequence[ChannelActivity] = ()
    ) -> ChannelView:
        """Turn what the participant sees into the answer for their instance.

        ``view`` is the one of :meth:`AppContactService.view` for the person's handle. Its
        addresses, conversations and file links are for people here and stay here. Raises
        ``LookupError`` if the chat ended meanwhile.
        """
        messages = _newest(view.messages)
        async with self._session_factory() as session:
            row = (
                await session.execute(
                    select(ManagedChannelBinding, Agent.avatar_image_id)
                    .select_from(ManagedChannelBinding)
                    .join(ManagedConversationLink)
                    .join(Agent, Agent.agent_id == ManagedConversationLink.target_agent_id)
                    .where(ManagedChannelBinding.binding_id == view.id)
                )
            ).one_or_none()
            if row is None or not remote_person_can_read(row[0]):
                raise LookupError("Contact not found")
            binding, picture = row
            person = await remote_person(session, binding.chat_id)
            assert person is not None
            artifacts = await session.execute(
                select(ArtifactRecordRow.artifact_id, ArtifactRecordRow.lineage_id).where(
                    ArtifactRecordRow.artifact_id.in_(
                        {file.artifact_id for message in messages for file in message.attachments}
                    )
                )
            )
            lineages = {file_id: lineage or file_id for file_id, lineage in artifacts.tuples()}
            grants = await document_grant_ids(
                session,
                person.principal_id,
                {("artifact", lineage) for lineage in lineages.values()}
                | {
                    ("deliverable", document.lineage_id)
                    for message in messages
                    for document in message.deliverables
                },
            )
        return ChannelView(
            status="active" if binding.active_route_key is not None else "completed",
            version=binding.federation_version,
            title=clean_line(view.title, MAX_TITLE_LENGTH),
            agent_name=clean_line(view.agent_name, MAX_NAME_LENGTH) or "Agent",
            agent_avatar=hashlib.sha256(picture.encode()).hexdigest()[:16] if picture else None,
            expires_at=_utc(binding.expires_at),
            can_reply=view.can_reply,
            working=view.working,
            messages=[
                ChannelMessage(
                    id=message.id,
                    direction=message.direction,
                    content=message.content,
                    occurred_at=_utc(message.occurred_at),
                    attachments=[
                        ChannelAttachment(
                            attachment_id=file.artifact_id,
                            grant_id=grants.get(("artifact", lineages.get(file.artifact_id, ""))),
                            filename=clean_line(file.filename, MAX_TITLE_LENGTH) or "file",
                            mime_type=file.mime_type,
                            size_bytes=file.size_bytes,
                        )
                        for file in message.attachments
                    ],
                    documents=[
                        ChannelDocument(
                            grant_id=grants.get(("deliverable", document.lineage_id)),
                            title=clean_line(document.title or "", MAX_TITLE_LENGTH) or "Document",
                            format=document.format,
                        )
                        for document in message.deliverables
                    ],
                )
                for message in messages
            ],
            shortened=len(messages) < len(view.messages),
            queued=[
                ChannelQueuedMessage(
                    id=message.id, content=message.content, occurred_at=_utc(message.occurred_at)
                )
                for message in view.queued[:MAX_SHOWN_MESSAGES]
            ],
            activity=list(activity[-MAX_ACTIVITY:]),
        )

    async def attachment(
        self, address: str, binding_id: str, message_id: str, attachment_id: str
    ) -> ArtifactRecordRow | None:
        """Return a file of a message if this person may read it now.

        Not once the owner stopped sharing its document with them, like for people here.
        """
        # It needs the document rules, which are built on this package.
        from cognis.core.app_contact_access import published_attachment

        async with self._session_factory() as session:
            binding = await self._readable(session, address, binding_id)
            publication = await session.get(AppChannelDeliveryRow, message_id)
            if binding is None or publication is None or publication.binding_id != binding_id:
                return None
            published = await published_attachment(session, publication, attachment_id)
            if published is None or publication.recipient_principal_id is None:
                return None
            lineage_id = published.artifact.lineage_id or published.artifact.artifact_id
            if await self._grants.was_revoked(
                session,
                document_resource("artifact", lineage_id),
                publication.recipient_principal_id,
            ):
                return None
            return published.artifact

    async def agent_picture(self, address: str, binding_id: str) -> bytes | None:
        """Return the picture of the chat's agent as WebP."""
        async with self._session_factory() as session:
            binding = await self._readable(session, address, binding_id)
            if binding is None:
                return None
            row = (
                await session.execute(
                    select(Agent.avatar_image_id, Agent.owner_email)
                    .select_from(Agent)
                    .join(
                        ManagedConversationLink,
                        ManagedConversationLink.target_agent_id == Agent.agent_id,
                    )
                    .where(ManagedConversationLink.link_id == binding.link_id)
                )
            ).one_or_none()
        if row is None or row[0] is None:
            return None
        return await self._profiles.picture(row[0], row[1])

    async def _readable(
        self, session: AsyncSession, address: str, binding_id: str
    ) -> ManagedChannelBinding | None:
        binding = await session.get(ManagedChannelBinding, binding_id)
        if binding is None or binding.chat_id != address or not remote_person_can_read(binding):
            return None
        owner = await session.get(User, binding.user_email)
        return binding if owner is not None and owner.is_active else None

    async def can_reach(self, address: str) -> bool:
        """Tell whether federation is active toward the person at this address now."""
        return self._federation.runtime is not None and (
            await self._federation.policy.is_active_toward(handle_origin(parse_handle(address)))
        )

    async def maintain(self) -> None:
        """End chats whose time ran out, and announce again what got lost. Run it with a lease.

        Reading stopped at that moment already. Most of these chats were finished before, so
        nothing else would touch them. An event is lost when the other instance was away for
        longer than events live, while its people can still read the chat.
        """
        chat = ManagedChannelBinding
        async with self._session_factory() as session:
            due = await session.scalars(
                select(chat)
                .where(
                    chat.channel_type == FEDERATED_CHANNEL,
                    chat.federation_ended_at.is_(None),
                    or_(
                        and_(chat.active_route_key.is_(None), chat.expires_at <= utc_now()),
                        and_(
                            chat.federation_notified_version < chat.federation_version,
                            ~exists().where(
                                FederationOutboxRow.resource_type == ResourceType.CHANNEL.value,
                                FederationOutboxRow.resource_id == chat.binding_id,
                            ),
                        ),
                    ),
                )
                .order_by(chat.binding_id)
                .limit(500)
                .with_for_update(skip_locked=True)
            )
            for binding in due.all():
                if remote_person_can_read(binding):
                    await _announce(session, binding)
                else:
                    await record_channel_change(session, binding)
            await session.commit()

    async def signal_activity(self, binding_id: str) -> None:
        """Say that the agent works on the answer, or that a reply waits, and pause a moment.

        Best effort: nothing is stored or repeated. What must arrive is a change with a
        version. The pause bounds how often the other instance reads the chat again.
        """
        async with self._session_factory() as session:
            binding = await session.get(ManagedChannelBinding, binding_id)
            if binding is None or not remote_person_can_read(binding):
                return
        person = parse_handle(binding.chat_id)
        origin = handle_origin(person)
        runtime = self._federation.runtime
        if runtime is None or not await self._federation.policy.is_active_toward(origin):
            return
        event = FederationEvent(
            event_id=uuid.uuid4().hex,
            kind=EventKind.RESOURCE_ACTIVITY,
            resource_type=ResourceType.CHANNEL,
            resource_id=binding_id,
            recipient=person.username,
            version=binding.federation_version,
        )
        with contextlib.suppress(FederationUnreachableError):
            await runtime.client.request(
                origin,
                "POST",
                EVENTS_PATH,
                subject=INSTANCE_SUBJECT,
                body=event.model_dump_json().encode(),
                headers={"Content-Type": "application/json"},
                max_response_bytes=_MAX_ANSWER_BYTES,
            )
        await asyncio.sleep(ACTIVITY_INTERVAL_SECONDS)


def _newest(messages: Sequence[AppContactMessage]) -> list[AppContactMessage]:
    """Return the newest messages that one answer can hold, in their order."""
    size, kept = 0, 0
    for message in reversed(messages[-MAX_SHOWN_MESSAGES:]):
        size += len(message.content.encode())
        if size > MAX_SHOWN_CONTENT_BYTES and kept:
            break
        kept += 1
    return list(messages[len(messages) - kept :])
