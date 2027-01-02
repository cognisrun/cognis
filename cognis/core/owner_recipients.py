"""Who a channel send of a rules session reaches, for Intaris's recipient rule.

After outside-written content reached a session, Intaris asks before a send
unless every destination matches the session's ``allow_recipients``. Channel
tools name destinations with opaque ``target_ref``s or provider addresses that
Intaris cannot read, so Cognis resolves them into the evaluation context
(``recipients``). A destination that is the session's own user (the owner of
the channel accounts it sends from) becomes :data:`OWNER_RECIPIENT`, which rules
sessions allow by default: untrusted content never blocks a reply to the owner.
Anything Cognis cannot resolve is left to Intaris, which then asks.

The destination is the one dispatch uses: a target's ``chat_id`` and an explicit
recipient after the same normalization the send applies
(``channels.recipients.normalize_recipient``). A recipient the send would refuse
is unresolved.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.channels.constants import APP_CHANNEL
from cognis.channels.recipients import normalize_recipient
from cognis.channels.target_refs import ChannelTargetRefCodec, ChannelTargetRefError
from cognis.models.channel import ChannelRecipient
from cognis.store.queries import get_channel_contact
from cognis.store.usernames import RemotePersonError, person_email

OWNER_RECIPIENT = "cognis:owner"

# Controller tools that deliver to a channel target or an explicit recipient.
_CHANNEL_SEND_TOOLS = frozenset({"send_channel_message", "agent_conversation_create_channel"})


async def channel_send_recipients(
    session_factory: async_sessionmaker[AsyncSession],
    codec: ChannelTargetRefCodec,
    *,
    user_email: str,
    tool_name: str,
    arguments: dict[str, Any],
) -> list[str] | None:
    """The destinations of a channel send, or ``None`` when Cognis cannot tell."""
    if tool_name not in _CHANNEL_SEND_TOOLS:
        return None
    target_ref = arguments.get("target_ref")
    recipient = arguments.get("recipient")
    if isinstance(target_ref, str) and target_ref:
        try:
            target = codec.decode(target_ref, user_email=user_email, expected_kind="target")
        except ChannelTargetRefError:
            return None
        if target.chat_kind != "direct" or not target.chat_id:
            # A group reaches everybody in it.
            return None
        # The send goes to the chat, whoever last wrote in it.
        channel_type, address = target.channel_type, target.chat_id
    elif isinstance(recipient, dict):
        try:
            normalized = normalize_recipient(ChannelRecipient.model_validate(recipient))
        except ValueError:
            # Pydantic's ValidationError and RecipientNormalizationError.
            return None
        if normalized.chat_kind != "direct":
            return None
        channel_type, address = normalized.channel_type, normalized.address
    else:
        return None
    async with session_factory() as db:
        owner = await _is_owner(db, channel_type, address, user_email)
    return [OWNER_RECIPIENT if owner else address]


async def _is_owner(db: AsyncSession, channel_type: str, address: str, user_email: str) -> bool:
    if channel_type == APP_CHANNEL:
        try:
            return await person_email(db, address) == user_email
        except RemotePersonError:
            return False
    # Only a contact the owner verified (paired) is the owner's own address.
    contact = await get_channel_contact(db, channel_type, address)
    return contact is not None and contact.verified and contact.user_email == user_email
