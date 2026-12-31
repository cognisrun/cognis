"""Chats that agents on other instances hold with people here (spec section 9.3).

The person sees such a chat like one with an agent here. Every read asks the owner's instance
in their name and nothing is kept, so an end applies to the next one. Whoever sends a reply
again uses its first key, and the owner's instance then does nothing.

Everything that arrives is foreign: messages are cleaned like foreign documents, and files
and pictures come through this instance.
"""

from __future__ import annotations

from collections.abc import Collection
from itertools import batched
from typing import Final
from urllib.parse import quote, urlencode

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from cognis.channels.contact_views import (
    AppContactMessage,
    AppContactQueuedMessage,
    AppContactView,
    ForeignContactFile,
)
from cognis.core.federation.channel_api import (
    CHANNELS_PATH,
    MAX_VIEW_BYTES,
    ChannelActivity,
    ChannelMessage,
    ChannelReceipt,
    ChannelReply,
    ChannelView,
)
from cognis.core.federation.document_api import MAX_FILE_BYTES, MAX_MEDIA_BYTES
from cognis.core.federation.events import ResourceType
from cognis.core.federation.foreign_content import picture_type
from cognis.core.federation.incoming import (
    OPEN_STATUSES,
    BlockTarget,
    IncomingItem,
    IncomingItems,
)
from cognis.core.federation.item_requests import (
    ForeignFile,
    ItemCall,
    ItemRequests,
    checked,
    download_type,
    not_available,
    parse,
)
from cognis.core.federation.service import FederationService
from cognis.core.federation.text import MAX_NAME_LENGTH, MAX_TITLE_LENGTH, clean_line
from cognis.core.feedback.primitives import FeedbackError
from cognis.store.federation_models import FederationInboundItemRow
from cognis.store.models import Conversation

_ITEM_ID_PREFIX: Final = "fit_"
_CONTACTS_PATH: Final = "/api/v1/app-contacts"
# A statement takes a limited number, and the other instance decides how many there are.
_IDS_AT_ONCE: Final = 1_000
# Pictures that a browser shows without reading them as a document.
_PICTURES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp", "image/avif"})


def is_foreign_contact(contact_id: str) -> bool:
    """Whether a contact ID names an incoming item and not a chat of this instance."""
    return contact_id.startswith(_ITEM_ID_PREFIX)


class SharedChannels(ItemRequests):
    """What a person here can do with the chats in their incoming items."""

    KIND = "channel"
    PATH = CHANNELS_PATH

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        federation: FederationService,
        incoming: IncomingItems,
    ) -> None:
        """``incoming`` decides for every call whether the person has access."""
        super().__init__(federation, incoming)
        self._session_factory = session_factory

    async def view(self, email: str, item_id: str) -> tuple[AppContactView, list[ChannelActivity]]:
        """Return the chat as it is now, and what its agent does at the moment.

        A chat that ended has no messages any more, only who it was with.
        """
        item = await self._item(email, item_id)
        if item.kind != self.KIND:
            raise FeedbackError(404, "not_found", "This item does not exist.")
        if item.status in OPEN_STATUSES:
            try:
                call = await self._call(email, item_id)
                remote = await self._read(call, ChannelView, [], limit=MAX_VIEW_BYTES)
            except FeedbackError as exc:
                if exc.status != 410:
                    raise
                item = await self._item(email, item_id)
            else:
                return await self._shown(call, item, remote), remote.activity
        return self._ended(item, await self._own_title(item)), []

    async def reply(self, email: str, item_id: str, content: str, client_message_id: str) -> None:
        """Send what the person wrote. Repeating it with the same key changes nothing."""
        call = await self._call(email, item_id)
        await self._write(
            call,
            ChannelReceipt,
            ["replies"],
            ChannelReply(content=content, client_message_id=client_message_id),
        )

    async def withdraw_queued(self, email: str, item_id: str, message_id: str) -> None:
        """Delete a reply that the agent did not receive yet."""
        call = await self._call(email, item_id)
        answer = await self._send(
            call, "DELETE", call.target(["queued", message_id]), limit=4096, part=True
        )
        parse(ChannelReceipt, answer)

    async def end(self, email: str, item_id: str, *, block: BlockTarget | None = None) -> None:
        """End the chat here at once, and there as soon as that instance can be reached."""
        item = await self._item(email, item_id)
        if item.kind != self.KIND:
            raise FeedbackError(404, "not_found", "This item does not exist.")
        await self._incoming.decline(email, item_id, block=block)

    async def file(
        self, email: str, item_id: str, message_id: str, attachment_id: str, filename: str
    ) -> ForeignFile:
        """Return a file that came with a message, to be saved or, as a picture, shown.

        ``filename`` is the name to save it under, as :meth:`view` put it into the address.
        """
        call = await self._call(email, item_id)
        stream, head, length = await self._open(
            call, ["messages", message_id, "attachments", attachment_id], limit=MAX_FILE_BYTES
        )
        return ForeignFile(download_type(head), filename, length, head, stream)

    async def avatar(self, email: str, item_id: str) -> ForeignFile:
        """Return the picture of the agent."""
        call = await self._call(email, item_id)
        stream, head, length = await self._open(call, ["avatar"], limit=MAX_MEDIA_BYTES)
        kind = picture_type(head)
        if kind is None:
            await stream.aclose()
            raise not_available()
        return ForeignFile(kind, "avatar", length, head, stream)

    async def _shown(
        self, call: ItemCall, item: IncomingItem, remote: ChannelView
    ) -> AppContactView:
        named = dict.fromkeys(
            grant_id
            for message in remote.messages
            for grant_id in (
                *(file.grant_id for file in message.attachments),
                *(document.grant_id for document in message.documents),
            )
            if grant_id is not None
        )
        shared = await self._documents(call, named)
        title = await self._own_title(item) or clean_line(remote.title, MAX_TITLE_LENGTH)
        return await checked(
            call,
            lambda: AppContactView(
                id=item.item_id,
                conversation_id=item.local_conversation_id,
                agent_name=clean_line(remote.agent_name, MAX_NAME_LENGTH) or "Agent",
                agent_avatar_url=None
                if remote.agent_avatar is None
                else f"{_CONTACTS_PATH}/{item.item_id}/avatar?v={remote.agent_avatar}",
                sender=item.owner,
                title=title or "Conversation",
                state=remote.status,
                expires_at=remote.expires_at,
                can_reply=remote.can_reply and remote.status == "active",
                messages=[_message(call, message, shared) for message in remote.messages],
                shortened=remote.shortened,
                working=remote.working,
                queued=[
                    AppContactQueuedMessage(
                        id=reply.id,
                        content=call.text.text(reply.content),
                        occurred_at=reply.occurred_at,
                    )
                    for reply in remote.queued
                ],
            ),
        )

    def _ended(self, item: IncomingItem, title: str | None) -> AppContactView:
        return AppContactView(
            id=item.item_id,
            conversation_id=item.local_conversation_id,
            agent_name="Agent",
            sender=item.owner,
            title=title or item.title or "Conversation",
            state="ended",
        )

    async def _own_title(self, item: IncomingItem) -> str | None:
        """Return the title that the person gave the chat, if they did."""
        if item.local_conversation_id is None:
            return None
        async with self._session_factory() as session:
            chat = await session.get(Conversation, item.local_conversation_id)
        return chat.title if chat is not None and chat.title_source != "app_contact" else None

    async def _documents(self, call: ItemCall, grant_ids: Collection[str]) -> dict[str, str]:
        """Return the person's items for documents that the chat's owner shares with them."""
        found: dict[str, str] = {}
        if not grant_ids:
            return found
        chat, document = FederationInboundItemRow, aliased(FederationInboundItemRow)
        async with self._session_factory() as session:
            for some in batched(grant_ids, _IDS_AT_ONCE):
                rows = await session.execute(
                    select(document.remote_id, document.item_id)
                    .join(chat, chat.instance_id == document.instance_id)
                    .where(
                        chat.item_id == call.item.item_id,
                        document.recipient_email == call.email,
                        document.owner_principal_id == chat.owner_principal_id,
                        document.remote_id.in_(some),
                        document.resource_type == ResourceType.GRANT.value,
                        document.status.in_(OPEN_STATUSES),
                    )
                )
                found |= {remote_id: item_id for remote_id, item_id in rows.tuples()}
        return found


def _message(call: ItemCall, message: ChannelMessage, shared: dict[str, str]) -> AppContactMessage:
    files = [
        ForeignContactFile(
            item_id=shared.get(file.grant_id or ""),
            title=(title := clean_line(file.filename, MAX_TITLE_LENGTH) or "file"),
            size_bytes=file.size_bytes,
            picture=file.mime_type in _PICTURES,
            href="/".join(
                (
                    _CONTACTS_PATH,
                    call.item.item_id,
                    "messages",
                    quote(message.id),
                    "files",
                    quote(file.attachment_id),
                )
            )
            + f"?{urlencode({'filename': title})}",
        )
        for file in message.attachments
    ]
    files += [
        ForeignContactFile(
            item_id=shared.get(document.grant_id or ""),
            title=clean_line(document.title, MAX_TITLE_LENGTH) or "Document",
        )
        for document in message.documents
    ]
    return AppContactMessage(
        id=message.id,
        direction=message.direction,
        content=call.text.text(message.content),
        occurred_at=message.occurred_at,
        files=files,
    )
