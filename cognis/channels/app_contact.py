"""Native app transport for sender-owned, bounded agent contact.

Managed bindings and the channel outbox remain the lifecycle and retry owners.
Recipient APIs project only published transport messages, never execution
history. A delivery pins its optional recipient-main-chat session before I/O;
retries append the same idempotent event even after session rotation.

The recipient is named by the address in ``chat_id``: the email of an account here, or the
handle ``@user@host`` of a person on another Cognis instance, who reads and answers through
that instance (docs/specs/08-federation.md, section 9). An email never starts with ``@``.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.channels.bindings import managed_contact_title
from cognis.channels.constants import (
    APP_CHANNEL,
    CHANNEL_RECIPIENT_MESSAGE_SOURCE,
    CHANNEL_TOOL_MESSAGE_SOURCE,
    FEDERATED_CHANNEL,
    MANAGED_CHANNEL_FINAL_SOURCE,
    app_like_channel,
)
from cognis.channels.contact_views import (
    AppContactAttachment,
    AppContactDeliverable,
    AppContactMessage,
    AppContactQueuedMessage,
    AppContactView,
)
from cognis.core.artifact_inputs import is_deliverable_attachment, safe_attachment_metadata
from cognis.core.contact_changes import ContactChanges
from cognis.core.deliverable_presentation import assistant_deliverable_event
from cognis.core.document_people import (
    grant_person_on_send,
    person_share_target,
    revoked_person_refs,
)
from cognis.core.federation.channels import (
    publish_to_remote_person,
    remote_person,
    remote_person_can_read,
)
from cognis.core.federation.identity import handle_origin, parse_handle
from cognis.core.federation.people import use_person
from cognis.core.image_variants import avatar_image_url
from cognis.core.inbox import publish_notification, stage_notification
from cognis.core.message_envelope import message_metadata
from cognis.models.channel import InboundMessage
from cognis.models.session import SessionEvent, with_session_events_turn_id
from cognis.runtime_context import RuntimeAccessContext, scoped_runtime_context
from cognis.store import queries
from cognis.store.content_liveness import deliverable_row_is_readable
from cognis.store.models import (
    AppChannelDeliveryRow,
    AppContactBlockRow,
    ArtifactRecordRow,
    ChannelAccountRow,
    ChannelDeliveryOutboxRow,
    ChannelInboundLedgerRow,
    Conversation,
    InboxNotificationRow,
    ManagedChannelBinding,
    ManagedConversationLink,
    User,
)
from cognis.store.usernames import lock_username, username_query

# A managed channel agent's final is a message it sends the participant, so the
# documents it carries are shared like an explicit send.
logger = logging.getLogger(__name__)

_DOCUMENT_SHARING_SOURCES = frozenset(
    {CHANNEL_TOOL_MESSAGE_SOURCE, CHANNEL_RECIPIENT_MESSAGE_SOURCE, MANAGED_CHANNEL_FINAL_SOURCE}
)
# The agent is answering the participant: a turn runs or its reply is being delivered.
_WORKING_BINDING_STATES = frozenset({"processing", "delivery_pending"})
# A participant reply waiting for the running turn; "withdrawn" is one they deleted.
_HELD = "held"
_WITHDRAWN = "withdrawn"


class RecipientAccessRevoked(ValueError):
    """The owner revoked the recipient's access before anything was published."""


class RemoteChatEnded(ValueError):
    """The person on another instance cannot read this chat any more, so nothing was published."""


@dataclass(frozen=True)
class AppPublication:
    """A published app message and the attachments its recipient cannot open."""

    message_id: str
    withheld_refs: tuple[str, ...] = ()


async def _share_on_send(
    db: AsyncSession,
    sender_email: str,
    agent_id: str,
    recipient_email: str,
    attachments: list[dict[str, Any]],
    delivery_id: str,
) -> None:
    """Grant the recipient the sent documents, each under its lineage lock.

    A revoked grant is never reopened; that document stays withheld.
    """
    for attachment in attachments:
        target = await person_share_target(db, sender_email, attachment)
        if target is not None:
            await grant_person_on_send(
                db,
                owner_email=sender_email,
                agent_id=agent_id,
                kind=target[0],
                ref=target[1],
                principal_email=recipient_email,
                delivery_id=delivery_id,
            )


if TYPE_CHECKING:
    from cognis.channels.managed import ManagedChannelService
    from cognis.core.document_people import DocumentPeople
    from cognis.core.events import EventBus
    from cognis.core.federation.sharing import FederationSharing
    from cognis.core.session import SessionManager
    from cognis.core.session_cache import SessionCache
    from cognis.core.turn_scheduler import TurnScheduler
    from cognis.providers.registry import ProviderRegistry


def is_remote_address(address: str) -> bool:
    """Whether a recipient address is the handle of a person on another instance."""
    return address.startswith("@")


def _is_participant(binding: ManagedChannelBinding, address: str) -> bool:
    """Whether a managed app exchange belongs to exactly this recipient, who may use it."""
    remote = binding.channel_type == FEDERATED_CHANNEL
    return (
        app_like_channel(binding.channel_type)
        and remote == is_remote_address(address)
        and binding.chat_id == address
        and binding.sender_id == address
        and (not remote or remote_person_can_read(binding))
    )


@dataclass(frozen=True)
class LiveExchange:
    """The sender-owned conversation answering an authorized participant right now."""

    owner_email: str
    conversation_id: str


async def working_contact_conversation_ids(
    db: AsyncSession, conversations: list[Conversation]
) -> set[str]:
    """Recipient contact rows whose exchange is answering them, as a sidebar activity state."""
    contacts: dict[str, tuple[str, str]] = {}
    for row in conversations:
        binding_id = (getattr(row, "context_data", None) or {}).get("app_contact_binding_id")
        if getattr(row, "context_type", None) == "web" and isinstance(binding_id, str):
            contacts[binding_id] = (row.conversation_id, row.user_email)
    if not contacts:
        return set()
    rows = await db.execute(
        select(ManagedChannelBinding.binding_id, ManagedChannelBinding.chat_id).where(
            ManagedChannelBinding.binding_id.in_(contacts),
            ManagedChannelBinding.channel_type == "web",
            ManagedChannelBinding.state.in_(_WORKING_BINDING_STATES),
            ManagedChannelBinding.active_route_key.is_not(None),
        )
    )
    return {
        contacts[binding_id][0]
        for binding_id, chat_id in rows.all()
        if contacts[binding_id][1] == chat_id
    }


class AppContactService:
    """Own local publication and recipient authorization, not agent execution."""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        session_manager: SessionManager,
        providers: ProviderRegistry,
        event_bus: EventBus,
        managed_channels: ManagedChannelService,
        turn_scheduler: TurnScheduler,
        session_cache: SessionCache | None = None,
        changes: ContactChanges | None = None,
        federation: FederationSharing | None = None,
        document_people: DocumentPeople | None = None,
    ) -> None:
        """``federation`` and ``document_people`` serve people on other instances."""
        self._session_factory = session_factory
        self._session_manager = session_manager
        self._providers = providers
        self._event_bus = event_bus
        self._managed_channels = managed_channels
        self._turn_scheduler = turn_scheduler
        self._session_cache = session_cache
        self._changes = changes or ContactChanges(event_bus)
        self._federation = federation
        self._document_people = document_people
        # One signal task per exchange; a change during it causes exactly one more.
        self._change_tasks: dict[str, asyncio.Task[None]] = {}
        self._changed_again: set[str] = set()

    def schedule_change(self, binding_id: str) -> None:
        """Signal an exchange change without making turns or transactions wait for it."""
        if binding_id in self._change_tasks:
            self._changed_again.add(binding_id)
            return
        self._change_tasks[binding_id] = asyncio.create_task(
            self._signal_changes(binding_id), name=f"app-contact-change:{binding_id}"
        )

    async def _signal_changes(self, binding_id: str) -> None:
        try:
            while True:
                self._changed_again.discard(binding_id)
                try:
                    await self.notify_changed(binding_id)
                except Exception:
                    logger.warning(
                        "App contact change signal failed for binding %s",
                        binding_id,
                        exc_info=True,
                    )
                if binding_id not in self._changed_again:
                    return
        finally:
            self._change_tasks.pop(binding_id, None)

    async def stop(self) -> None:
        """Cancel pending change signals; open views re-read on reconnect."""
        tasks = list(self._change_tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def deliver(self, delivery_id: str) -> AppPublication:
        """Publish an existing web outbox item exactly once to its recipient.

        Raises ``RecipientAccessRevoked`` without publishing anything when the owner
        revoked the recipient's access to an attachment before publication started.
        A revocation that lands later withholds only that attachment: the message is
        published, no grant is written, and the publication reports it.
        """
        async with self._session_factory() as db:
            outbox = await db.get(ChannelDeliveryOutboxRow, delivery_id)
            if outbox is not None and outbox.channel_type == FEDERATED_CHANNEL:
                sender_email = outbox.user_email
                # The publication starts with its locks, not with what was read before them.
                await db.rollback()
                await self._publish_remotely(db, delivery_id, sender_email)
                return AppPublication(message_id=delivery_id)
            if outbox is None or outbox.channel_type != APP_CHANNEL:
                raise ValueError("App delivery not found")
            account = await queries.get_channel_account(db, outbox.account_id)
            recipient = await db.get(User, outbox.chat_id)
            sender = await db.get(User, outbox.user_email)
            agent = await queries.get_agent(db, account.agent_id) if account else None
            if (
                account is None
                or not account.enabled
                or account.channel_type != "web"
                or account.user_email != outbox.user_email
                or agent is None
                or agent.status != "active"
                or recipient is None
                or not recipient.is_active
                or sender is None
                or not sender.is_active
                or sender.role == "viewer"
            ):
                raise ValueError("App destination unavailable")
            if await db.get(AppContactBlockRow, (recipient.email, sender.email)):
                raise ValueError("App contact is blocked by the recipient")
            projection = await db.get(AppChannelDeliveryRow, delivery_id)
            already_published = projection is not None and projection.published_at is not None
            binding = (
                await db.get(ManagedChannelBinding, outbox.managed_binding_id)
                if outbox.managed_binding_id
                else None
            )
            link = await db.get(ManagedConversationLink, binding.link_id) if binding else None
            if outbox.managed_binding_id and (
                binding is None
                or binding.channel_type != "web"
                or binding.chat_id != recipient.email
                or binding.sender_id != recipient.email
                or binding.user_email != sender.email
                or binding.account_id != account.account_id
                or link is None
                or link.target_agent_id != agent.agent_id
            ):
                raise ValueError("App managed route mismatch")
            shared = (
                agent.owner_email == recipient.email
                or (await queries.get_active_agent_grant(db, agent.agent_id, recipient.email))
                is not None
            )
            recipient_email = recipient.email
            sender_email = sender.email
            agent_id = agent.agent_id
            agent_owner = agent.owner_email
            agent_name = agent.display_name or agent.name
            text = outbox.fallback_text or ""
            attachments = list(outbox.attachments_json or [])
            # Explicit sends share the attached documents with the recipient; other app
            # traffic keeps delivery-scoped attachment access.
            shares_documents = (
                outbox.source_type in _DOCUMENT_SHARING_SOURCES and recipient_email != sender_email
            )
            if not already_published:
                from cognis.core.artifact_inputs import outbound_artifact_grant_is_valid

                for attachment in attachments:
                    artifact = await queries.get_artifact_record(
                        db, attachment.get("artifact_id", "")
                    )
                    if not await outbound_artifact_grant_is_valid(
                        db,
                        attachment=attachment,
                        artifact=artifact,
                        owner_email=sender_email,
                    ):
                        raise ValueError("App attachment is no longer available")
                # Refusal is possible only before the projection exists: from then on a
                # main-chat append may already be visible, so a later revocation
                # withholds that document instead.
                if (
                    projection is None
                    and shares_documents
                    and await revoked_person_refs(db, sender_email, recipient_email, attachments)
                ):
                    raise RecipientAccessRevoked(
                        "Recipient access to an app attachment was revoked"
                    )
            document_events = []
            for attachment in attachments:
                if is_deliverable_attachment(attachment):
                    document = await queries.get_deliverable(db, attachment["artifact_id"])
                    if document is None or not deliverable_row_is_readable(document):
                        raise ValueError("App attachment is no longer available")
                    # The recipient's chat shows the sent revision in the normal
                    # deliverable viewer; its revision bar reaches newer ones.
                    event = assistant_deliverable_event(document)
                    event.data["app_delivery_id"] = delivery_id
                    document_events.append(event)
            file_attachments = [
                attachment
                for attachment in attachments
                if not is_deliverable_attachment(attachment)
            ]
            needs_main = projection is None and binding is None and shared

        destination_conversation_id = None
        destination_session_id = None
        if needs_main:
            # Do not inherit the initiating turn's policy or executor identity.
            with scoped_runtime_context(
                user_email=recipient_email,
                agent_id=agent_id,
                agent_owner_email=agent_owner,
                access_context=RuntimeAccessContext(
                    user_email=recipient_email, agent_owner_email=agent_owner
                ),
            ):
                conversation = await self._session_manager.get_or_create_agent_direct_conversation(
                    user_email=recipient_email,
                    agent_id=agent_id,
                )
                if conversation.active_session_id:
                    destination_session_id = conversation.active_session_id
                else:
                    root = await self._session_manager.ensure_root_session(
                        conversation_id=conversation.conversation_id,
                        user_email=recipient_email,
                        agent_id=agent_id,
                        intention="Receive messages in the main conversation.",
                    )
                    destination_session_id = root.session_id
                destination_conversation_id = conversation.conversation_id

        async with self._session_factory() as db:
            # The channel outbox lease serializes publishers for this delivery.
            projection = await db.get(AppChannelDeliveryRow, delivery_id)
            if projection is None:
                if binding is not None or not shared:
                    # This is a recipient-facing index, not another agent runtime.
                    # The outbox lease owns one-shot creation; managed exchanges
                    # also lock their binding over metadata work, never I/O.
                    contact_id = binding.binding_id if binding else delivery_id
                    if binding is not None:
                        await db.get(
                            ManagedChannelBinding, binding.binding_id, with_for_update=True
                        )
                    contact = (
                        await db.execute(
                            select(Conversation).where(
                                Conversation.user_email == recipient_email,
                                Conversation.context_type == "web",
                                Conversation.context_ref == contact_id,
                            )
                        )
                    ).scalar_one_or_none()
                    if contact is None:
                        contact = await queries.create_conversation(
                            db,
                            recipient_email,
                            agent_id,
                            "web",
                            context_ref=contact_id,
                            title=(
                                await managed_contact_title(db, binding, agent_name)
                                if binding
                                else f"Message from {agent_name}"[:200]
                            ),
                            title_source="app_contact",
                            context_data={
                                "sender_email": sender_email,
                                "agent_name": agent_name,
                                "app_contact_binding_id": contact_id,
                            },
                        )
                    destination_conversation_id = contact.conversation_id
                # Last point where a revocation refuses the whole message.
                if shares_documents and await revoked_person_refs(
                    db, sender_email, recipient_email, attachments
                ):
                    raise RecipientAccessRevoked(
                        "Recipient access to an app attachment was revoked"
                    )
                projection = AppChannelDeliveryRow(
                    delivery_id=delivery_id,
                    recipient_email=recipient_email,
                    sender_agent_name=agent_name[:200],
                    binding_id=outbox.managed_binding_id,
                    destination_conversation_id=destination_conversation_id,
                    destination_session_id=destination_session_id,
                )
                db.add(projection)
                await db.commit()
            destination_conversation_id = projection.destination_conversation_id
            destination_session_id = projection.destination_session_id
            agent_name = projection.sender_agent_name

        if destination_session_id and not already_published:
            with scoped_runtime_context(
                user_email=recipient_email,
                agent_id=agent_id,
                agent_owner_email=agent_owner,
                access_context=RuntimeAccessContext(
                    user_email=recipient_email, agent_owner_email=agent_owner
                ),
            ):
                async with self._session_factory() as db:
                    destination = await queries.get_session_row(db, destination_session_id)
                if destination is None:
                    raise ValueError("App destination session unavailable")
                if not destination.intaris_session_id:
                    raise RuntimeError("Recipient event store session unavailable")
                appended = await self._providers.guardrails.record_events(
                    session_id=destination.intaris_session_id,
                    events=with_session_events_turn_id(
                        [
                            SessionEvent(
                                type="assistant_message",
                                timestamp=_utc(outbox.created_at),
                                data={
                                    "role": "assistant",
                                    "content": f"Message from {agent_name} on behalf of {sender_email}:\n\n{text}",
                                    "source": "app_contact",
                                    "channel": "web",
                                    "sender": sender_email,
                                    "untrusted": True,
                                    "message_metadata": message_metadata(
                                        ts=_utc(outbox.created_at),
                                        channel="web",
                                        sender=sender_email,
                                        untrusted=True,
                                    ),
                                    "app_delivery_id": delivery_id,
                                    "attachments": [
                                        {**attachment, "app_delivery_id": delivery_id}
                                        for attachment in safe_attachment_metadata(file_attachments)
                                    ],
                                },
                            ),
                            *document_events,
                        ],
                        None,
                    ),
                    idempotency_key=f"{destination.intaris_session_id}:app_contact:{delivery_id}",
                    user_email=recipient_email,
                    agent_id=agent_id,
                    agent_owner_email=sender_email,
                )
                if not appended.ok:
                    raise RuntimeError("Recipient message was not persisted")
            if self._session_cache is not None:
                await self._session_cache.invalidate_canonical(destination_session_id)

        now = datetime.now(UTC)
        contact_id = outbox.managed_binding_id or delivery_id
        href = (
            f"/chat/{destination_conversation_id}"
            if destination_conversation_id
            else f"/contacts/{contact_id}"
        )
        async with self._session_factory() as db:
            projection = await db.get(AppChannelDeliveryRow, delivery_id)
            assert projection is not None
            if shares_documents and projection.published_at is None:
                # Sharing commits with ``published_at``. The main-chat events were appended
                # just before, so a revocation that won a lineage lock since the admission
                # check cannot stop the message any more: that document is withheld (no
                # grant) and reported, exactly as if the owner revoked right after sharing.
                await _share_on_send(
                    db, sender_email, agent_id, recipient_email, attachments, delivery_id
                )
            withheld_refs = (
                tuple(await revoked_person_refs(db, sender_email, recipient_email, attachments))
                if shares_documents
                else ()
            )
            projection.published_at = projection.published_at or now
            inbox_id = f"inbox_app_{uuid.uuid5(uuid.NAMESPACE_URL, delivery_id).hex}"
            notification = None
            if not outbox.managed_binding_id and not destination_conversation_id:
                notification = await db.get(InboxNotificationRow, inbox_id)
            if (
                notification is None
                and not outbox.managed_binding_id
                and not destination_conversation_id
            ):
                notification = stage_notification(
                    db,
                    user_email=recipient_email,
                    kind="agent_contact",
                    title=f"Message from {agent_name}",
                    body=f"On behalf of {sender_email}. " + f"No return route.\n\n{text}",
                    href=href,
                )
                notification.notification_id = inbox_id
            if destination_conversation_id and not already_published:
                await queries.mark_conversation_unread(db, destination_conversation_id)
                contact = await db.get(Conversation, destination_conversation_id)
                if contact is not None:
                    contact.last_message_at = now
                    contact.updated_at = now
                if destination_session_id is None and not await db.scalar(
                    select(AppChannelDeliveryRow.delivery_id)
                    .where(
                        AppChannelDeliveryRow.destination_conversation_id
                        == destination_conversation_id,
                        AppChannelDeliveryRow.delivery_id != delivery_id,
                        AppChannelDeliveryRow.published_at.is_not(None),
                    )
                    .limit(1)
                ):
                    await queries.touch_sidebar_metadata_revision(db, recipient_email)
            await db.commit()
        await publish_notification(self._event_bus, notification)
        if destination_conversation_id:
            await self._changes.publish(destination_conversation_id, recipient_email)
        return AppPublication(message_id=delivery_id, withheld_refs=withheld_refs)

    async def _publish_remotely(
        self, db: AsyncSession, delivery_id: str, sender_email: str
    ) -> None:
        """Publish a message for a person on another instance, exactly once.

        Everything commits together: the message, read access to the documents in it, the
        new version of the chat and the event for the person's instance. So a retry finds
        either all of it or nothing, and a refusal leaves nothing behind.
        """
        from cognis.channels.managed import managed_delivery_fence_valid
        from cognis.core.artifact_inputs import outbound_artifact_grant_is_valid

        if self._federation is None or self._document_people is None:
            raise ValueError("App destination unavailable")
        # Account, chat, documents, instance, person: the lock order of federation.
        await lock_username(db, sender_email)
        outbox = await db.get(ChannelDeliveryOutboxRow, delivery_id)
        if outbox is None:
            raise ValueError("App delivery not found")
        valid = await managed_delivery_fence_valid(db, outbox, lock=True)
        if await db.get(AppChannelDeliveryRow, delivery_id) is not None:
            return
        address = outbox.chat_id
        binding = await db.get(ManagedChannelBinding, outbox.managed_binding_id)
        if not valid or binding is None or binding.channel_type != FEDERATED_CHANNEL:
            raise ValueError("App managed route mismatch")
        if binding.federation_ended_at is not None or _utc(binding.expires_at) <= datetime.now(UTC):
            raise RemoteChatEnded("The participant cannot read this chat any more")
        account = await queries.get_channel_account(db, outbox.account_id)
        agent = await queries.get_agent(db, account.agent_id) if account else None
        sender = await db.get(User, sender_email)
        person = await remote_person(db, address)
        policy = await self._federation.federation.policy.read_in(db)
        if (
            account is None
            or not account.enabled
            or account.channel_type != APP_CHANNEL
            or account.user_email != sender_email
            or agent is None
            or agent.status != "active"
            or sender is None
            or not sender.is_active
            or sender.role == "viewer"
            or person is None
            or not policy.active_toward(handle_origin(parse_handle(address)))
        ):
            raise ValueError("App destination unavailable")
        attachments = list(outbox.attachments_json or [])
        for attachment in attachments:
            if not await outbound_artifact_grant_is_valid(
                db,
                attachment=attachment,
                artifact=await queries.get_artifact_record(db, attachment.get("artifact_id", "")),
                owner_email=sender_email,
            ):
                raise ValueError("App attachment is no longer available")
        if await self._document_people.refuses_remote(
            db, sender_email, person.principal_id, attachments
        ):
            raise RecipientAccessRevoked("Recipient access to an app attachment was revoked")
        # The documents of earlier messages come with the first read of the chat.
        if binding.federation_notified_version > 0:
            await self._document_people.grant_remote_on_send(
                db,
                owner_email=sender_email,
                agent_id=agent.agent_id,
                target_ref=person.principal_id,
                sent={outbox.delivery_id: attachments},
            )
        await use_person(db, person.principal_id)
        await publish_to_remote_person(
            db,
            binding,
            AppChannelDeliveryRow(
                delivery_id=outbox.delivery_id,
                recipient_principal_id=person.principal_id,
                sender_agent_name=(agent.display_name or agent.name)[:200],
                binding_id=binding.binding_id,
            ),
        )
        await db.commit()

    async def view(self, contact_id: str, recipient_email: str) -> AppContactView:
        """Authorize an exact recipient and project delivered traffic only.

        ``recipient_email`` is the handle for a person on another instance. Such a view is
        only for :meth:`cognis.core.federation.channels.RemoteChannels.describe`.
        """
        async with self._session_factory() as db:
            remote = is_remote_address(recipient_email)
            person = await remote_person(db, recipient_email) if remote else None
            if remote and person is None:
                raise LookupError("Contact not found")
            publications = list(
                (
                    await db.execute(
                        select(AppChannelDeliveryRow, ChannelDeliveryOutboxRow)
                        .join(ChannelDeliveryOutboxRow)
                        .where(
                            AppChannelDeliveryRow.recipient_email == recipient_email
                            if person is None
                            else AppChannelDeliveryRow.recipient_principal_id
                            == person.principal_id,
                            AppChannelDeliveryRow.published_at.is_not(None),
                            (
                                or_(
                                    AppChannelDeliveryRow.binding_id == contact_id,
                                    AppChannelDeliveryRow.delivery_id == contact_id,
                                )
                            ),
                        )
                        .order_by(
                            AppChannelDeliveryRow.published_at, AppChannelDeliveryRow.delivery_id
                        )
                    )
                ).all()
            )
            if not publications:
                raise LookupError("Contact not found")
            first, first_outbox = publications[0]
            account = await queries.get_channel_account(db, first_outbox.account_id)
            agent = await queries.get_agent(db, account.agent_id) if account else None
            if account is None or agent is None:
                raise LookupError("Contact not found")
            binding = (
                await db.get(ManagedChannelBinding, first.binding_id) if first.binding_id else None
            )
            sender = await db.get(User, first_outbox.user_email)
            if remote and (
                binding is None
                or not _is_participant(binding, recipient_email)
                or sender is None
                or not sender.is_active
            ):
                raise LookupError("Contact not found")
            blocked = await db.get(AppContactBlockRow, (recipient_email, first_outbox.user_email))
            recipient_conversation = (
                await db.get(Conversation, first.destination_conversation_id)
                if first.destination_conversation_id
                else None
            )
            title = (
                recipient_conversation.title
                if recipient_conversation and recipient_conversation.title
                else await managed_contact_title(db, binding, first.sender_agent_name)
                if binding
                else "Message"
            )
            active = (
                binding is not None
                and binding.chat_id == recipient_email
                and binding.sender_id == recipient_email
                and binding.active_route_key is not None
                and _utc(binding.expires_at) > datetime.now(UTC)
                and account.enabled
                and agent.status == "active"
                and not blocked
            )
            if active and remote and binding is not None:
                from cognis.channels.managed import is_finishing

                link = await db.get(ManagedConversationLink, binding.link_id)
                active = link is not None and not is_finishing(link)
            # Replies close at expiry, but an admitted turn still answers and delivers.
            working = (
                binding is not None
                and binding.chat_id == recipient_email
                and binding.active_route_key is not None
                and binding.state in _WORKING_BINDING_STATES
                and not blocked
            )
            attachment_ids = {
                raw["artifact_id"]
                for _, outbound in publications
                for raw in (outbound.attachments_json or [])
                if isinstance(raw, dict) and isinstance(raw.get("artifact_id"), str)
            }
            # Older published outboxes did not carry the metadata required by chat previews.
            artifacts = {
                row.artifact_id: row
                for row in (
                    await db.scalars(
                        select(ArtifactRecordRow).where(
                            ArtifactRecordRow.artifact_id.in_(attachment_ids)
                        )
                    )
                )
            }
            messages = [
                AppContactMessage(
                    id=outbound.delivery_id,
                    direction="incoming",
                    content=outbound.fallback_text or "",
                    occurred_at=publication.published_at,
                    attachments=[
                        AppContactAttachment(
                            artifact_id=raw["artifact_id"],
                            filename=raw.get("filename") or raw["artifact_id"],
                            href=f"/api/v1/app-contacts/messages/{outbound.delivery_id}/attachments/{raw['artifact_id']}",
                            kind=artifacts[raw["artifact_id"]].kind
                            if raw["artifact_id"] in artifacts
                            else raw.get("kind") or "file",
                            mime_type=artifacts[raw["artifact_id"]].mime_type
                            if raw["artifact_id"] in artifacts
                            else raw.get("mime_type") or "application/octet-stream",
                            size_bytes=artifacts[raw["artifact_id"]].size_bytes
                            if raw["artifact_id"] in artifacts
                            else raw.get("size_bytes") or 0,
                            app_delivery_id=outbound.delivery_id,
                        )
                        for raw in (outbound.attachments_json or [])
                        if isinstance(raw, dict)
                        and isinstance(raw.get("artifact_id"), str)
                        and not is_deliverable_attachment(raw)
                    ],
                    deliverables=[
                        AppContactDeliverable(
                            deliverable_id=raw["artifact_id"], **raw["deliverable"]
                        )
                        for raw in (outbound.attachments_json or [])
                        if is_deliverable_attachment(raw)
                    ],
                )
                for publication, outbound in publications
            ]
            if binding is not None:
                inbound = (
                    (
                        await db.execute(
                            select(ChannelInboundLedgerRow).where(
                                ChannelInboundLedgerRow.binding_id == binding.binding_id,
                                ChannelInboundLedgerRow.sender_id == recipient_email,
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                messages.extend(
                    AppContactMessage(
                        id=row.inbound_id,
                        direction="outgoing",
                        content=row.content,
                        occurred_at=row.occurred_at,
                    )
                    for row in inbound
                    if row.disposition not in {_HELD, _WITHDRAWN}
                )
                queued = [
                    AppContactQueuedMessage(
                        id=row.inbound_id, content=row.content, occurred_at=row.occurred_at
                    )
                    for row in sorted(
                        inbound, key=lambda row: (_utc(row.occurred_at), row.inbound_id)
                    )
                    if row.disposition == _HELD
                ]
            else:
                queued = []
            messages.sort(key=lambda message: (_utc(message.occurred_at), message.id))
            return AppContactView(
                sender_disabled=sender is not None and not sender.is_active,
                id=first.binding_id or first.delivery_id,
                conversation_id=first.destination_conversation_id,
                agent_name=agent.display_name or agent.name,
                agent_avatar_url=(
                    avatar_image_url(
                        agent.avatar_image_id, conversation_id=first.destination_conversation_id
                    )
                    if agent.avatar_image_id and first.destination_conversation_id
                    else avatar_image_url(agent.avatar_image_id, contact_id=first.delivery_id)
                    if agent.avatar_image_id
                    else agent.avatar_url
                ),
                sender_email=first_outbox.user_email,
                title=title,
                state=binding.state if binding else "one_shot",
                expires_at=binding.expires_at if binding else None,
                can_reply=bool(active),
                blocked=bool(blocked),
                main_conversation_id=(
                    first.destination_conversation_id if first.destination_session_id else None
                ),
                messages=messages,
                working=bool(working),
                queued=queued,
            )

    async def reply(
        self, contact_id: str, recipient_email: str, content: str, client_message_id: str
    ) -> str:
        """Route an authenticated participant reply through managed admission."""
        view = await self.view(contact_id, recipient_email)
        remote = is_remote_address(recipient_email)
        message_id = (
            f"app_reply_{uuid.uuid5(uuid.NAMESPACE_URL, contact_id + ':' + client_message_id).hex}"
        )
        if not view.can_reply:
            # The answer to an earlier attempt can get lost on the way to another instance.
            if remote and await self._has_reply(contact_id, message_id):
                return "accepted"
            raise ValueError("This contact no longer accepts replies")
        async with self._session_factory() as db:
            binding = await db.get(ManagedChannelBinding, contact_id)
            assert binding is not None
            message = InboundMessage(
                channel_type=FEDERATED_CHANNEL if remote else APP_CHANNEL,
                account_id=binding.account_id,
                sender_id=recipient_email,
                sender_name=await _participant_name(db, recipient_email),
                chat_id=recipient_email,
                chat_type="direct",
                thread_id=binding.thread_key or None,
                message_id=message_id,
                content=content,
                timestamp=datetime.now(UTC),
                platform_data={"app_binding_id": contact_id},
            )
            owner_email = binding.user_email
            link = await db.get(ManagedConversationLink, binding.link_id)
            assert link is not None
            agent_id = link.target_agent_id
        # The authenticated recipient is a participant, not the runtime owner.
        with scoped_runtime_context(
            user_email=owner_email,
            agent_id=agent_id,
            access_context=RuntimeAccessContext(
                user_email=owner_email,
                agent_owner_email=owner_email,
            ),
        ):
            admission = await self._managed_channels.admit_inbound(message, user_email=owner_email)
            if admission is None:
                if remote and await self._has_reply(contact_id, message_id):
                    return "accepted"
                raise ValueError("This contact no longer accepts replies")
            if not isinstance(admission, bool):
                error = await self._managed_channels.submit_participant_admission(
                    message, admission
                )
                if error is not None:
                    raise ValueError(error.message)
        self.schedule_change(contact_id)
        return "accepted"

    async def _has_reply(self, contact_id: str, message_id: str) -> bool:
        async with self._session_factory() as db:
            return (
                await db.scalar(
                    select(ChannelInboundLedgerRow.inbound_id).where(
                        ChannelInboundLedgerRow.binding_id == contact_id,
                        ChannelInboundLedgerRow.message_id == message_id,
                    )
                )
                is not None
            )

    async def withdraw_queued(self, contact_id: str, recipient_email: str, message_id: str) -> None:
        """Delete the participant's held reply before the agent receives it."""
        async with self._session_factory() as db:
            binding = await db.get(ManagedChannelBinding, contact_id, with_for_update=True)
            if binding is None or not _is_participant(binding, recipient_email):
                raise LookupError("Contact not found")
            held = (
                await db.execute(
                    select(ChannelInboundLedgerRow)
                    .where(
                        ChannelInboundLedgerRow.inbound_id == message_id,
                        ChannelInboundLedgerRow.binding_id == contact_id,
                        ChannelInboundLedgerRow.sender_id == recipient_email,
                    )
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if held is None:
                raise LookupError("Queued message not found")
            if held.disposition != _HELD:
                raise ValueError("The agent already received this message")
            held.disposition = _WITHDRAWN
            link = await db.get(ManagedConversationLink, binding.link_id)
            owner_email = binding.user_email
            agent_id = link.target_agent_id if link is not None else None
            await db.commit()
        # A FIFO admission that selected this reply fails its fence; admit the next one so
        # the remaining replies never stall behind a withdrawn one.
        with scoped_runtime_context(
            user_email=owner_email,
            agent_id=agent_id,
            access_context=RuntimeAccessContext(
                user_email=owner_email, agent_owner_email=owner_email
            ),
        ):
            await self._managed_channels.submit_next_held(contact_id)
        self.schedule_change(contact_id)

    async def live_exchange(self, contact_id: str, recipient_email: str) -> LiveExchange | None:
        """Locate the sender conversation currently answering this exact participant."""
        async with self._session_factory() as db:
            binding = await db.get(ManagedChannelBinding, contact_id)
            if (
                binding is None
                or not _is_participant(binding, recipient_email)
                or binding.active_route_key is None
                or binding.state not in _WORKING_BINDING_STATES
            ):
                return None
            if await db.get(AppContactBlockRow, (recipient_email, binding.user_email)) is not None:
                return None
            link = await db.get(ManagedConversationLink, binding.link_id)
            if link is None:
                return None
            return LiveExchange(
                owner_email=link.user_email, conversation_id=link.target_conversation_id
            )

    async def notify_changed(self, binding_id: str) -> None:
        """Tell the participant's open views that their exchange changed."""
        async with self._session_factory() as db:
            destination = (
                await db.execute(
                    select(
                        AppChannelDeliveryRow.destination_conversation_id,
                        AppChannelDeliveryRow.recipient_email,
                    )
                    .where(
                        AppChannelDeliveryRow.binding_id == binding_id,
                        AppChannelDeliveryRow.published_at.is_not(None),
                        AppChannelDeliveryRow.destination_conversation_id.is_not(None),
                    )
                    .limit(1)
                )
            ).first()
        if destination is not None:
            await self._changes.publish(destination[0], destination[1])
        elif self._federation is not None:
            await self._federation.channels.signal_activity(binding_id)

    async def end(self, contact_id: str, recipient_email: str, *, block: bool) -> None:
        """Refuse this exchange, optionally refusing future sender contact."""
        view = await self.view(contact_id, recipient_email)
        assert view.sender_email is not None
        async with self._session_factory() as db:
            if block and not await db.get(AppContactBlockRow, (recipient_email, view.sender_email)):
                db.add(
                    AppContactBlockRow(
                        recipient_email=recipient_email, sender_email=view.sender_email
                    )
                )
            await db.commit()
        if view.expires_at is not None:
            await self._managed_channels.end_app_contact(
                binding_id=contact_id, recipient_address=recipient_email
            )
            self.schedule_change(contact_id)

    async def end_remotely(self, contact_id: str, address: str) -> None:
        """End an exchange for a person on another instance, which keeps their blocks.

        Repeating it, or ending what ended already, changes nothing.
        """
        await self._managed_channels.end_app_contact(
            binding_id=contact_id, recipient_address=address
        )


def _utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


async def _participant_name(db: AsyncSession, address: str) -> str:
    """Return how the agent sees who answers. A remote name always comes with the handle."""
    if is_remote_address(address):
        person = await remote_person(db, address)
        name = person.display_name if person is not None else None
        return f"{name} ({address})" if name else address
    recipient = await db.get(User, address)
    assert recipient is not None
    return recipient.name or address


async def observe_federated_recipient(
    db: AsyncSession, *, account: ChannelAccountRow, user_email: str, address: str
) -> None:
    """Record a person on another instance as a target of an agent's app channel.

    ``address`` is the handle from a target reference, so a people search asked the person's
    instance before. Does nothing for a person who was forgotten meanwhile.
    """
    if (
        account.channel_type != APP_CHANNEL
        or not account.enabled
        or account.user_email != user_email
        or await remote_person(db, address) is None
    ):
        return
    await queries.upsert_channel_observed_target(
        db,
        user_email=user_email,
        account_id=account.account_id,
        channel_type=FEDERATED_CHANNEL,
        chat_id=address,
        sender_id=address,
        chat_kind="direct",
        display_name=await _participant_name(db, address),
    )
    await db.commit()


async def observe_app_recipient(
    db: AsyncSession, *, accounts: list[ChannelAccountRow], user_email: str, query: str
) -> None:
    """Resolve an exact active user without exposing a browsable user directory.

    ``query`` is an email or ``@username``. A bare word never resolves: usernames
    often repeat an email's local part, so guessing them must stay deliberate.
    """
    from sqlalchemy import func

    query = query.strip().lower()
    if "@" not in query:
        return
    if query.startswith("@"):
        username = username_query(query)
        if username is None:
            return
        match = User.username == username
    else:
        match = func.lower(User.email) == query
    recipient = (
        await db.execute(select(User).where(match, User.is_active.is_(True)))
    ).scalar_one_or_none()
    if recipient is None:
        return
    if await db.get(AppContactBlockRow, (recipient.email, user_email)) is not None:
        return
    for account in accounts:
        if account.channel_type != "web" or not account.enabled:
            continue
        await queries.upsert_channel_observed_target(
            db,
            user_email=user_email,
            account_id=account.account_id,
            channel_type="web",
            chat_id=recipient.email,
            sender_id=recipient.email,
            chat_kind="direct",
            display_name=recipient.name or recipient.email,
        )
    await db.commit()
