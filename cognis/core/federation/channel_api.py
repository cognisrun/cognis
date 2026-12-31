"""What two instances agree on about a managed chat (spec section 9.2).

The owner's instance builds these models and the person's instance checks them, so both
sides of the contract have the same shape and limits. They hold no email address and no ID
of a conversation, session, turn or tool call of the owner.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from cognis.core.federation.events import RESOURCE_ID_PATTERN

CHANNELS_PATH = "/federation/v1/channels"

MAX_REPLY_LENGTH = 32_000
# A reply in JSON, where every character can take six bytes.
MAX_REPLY_BYTES = 6 * MAX_REPLY_LENGTH + 4 * 1024
# The newest messages that fit are sent. The answer may be longer because of what is not text.
MAX_SHOWN_CONTENT_BYTES = 4 * 1024 * 1024
MAX_SHOWN_MESSAGES = 1_000
MAX_VIEW_BYTES = 16 * 1024 * 1024
MAX_ACTIVITY = 200
# A part of a chat is asked for again when something changed. While the agent works that can
# be many times a second, so its instance waits this long between two notices.
ACTIVITY_INTERVAL_SECONDS = 2.0

_Id = Annotated[str, Field(pattern=RESOURCE_ID_PATTERN)]


class _Wire(BaseModel):
    # Unknown members are ignored, so a newer instance can add some.
    model_config = ConfigDict(frozen=True, extra="ignore", hide_input_in_errors=True)


class ChannelAttachment(_Wire):
    """A file sent with a message. Its content is below ``/messages/{id}/attachments``."""

    attachment_id: _Id
    # Set when it is a document that its owner shares with this person as well.
    grant_id: _Id | None = None
    filename: str
    mime_type: str
    size_bytes: Annotated[int, Field(ge=0)] = 0


class ChannelDocument(_Wire):
    """A document sent with a message. It is opened as a shared document (section 10)."""

    # Null when its owner does not share it with this person any more.
    grant_id: _Id | None = None
    title: str
    format: str


class ChannelMessage(_Wire):
    """One message, as the person at the other end sees it."""

    id: _Id
    direction: Literal["incoming", "outgoing"]
    content: str
    occurred_at: datetime
    attachments: list[ChannelAttachment] = Field(default_factory=list, max_length=100)
    documents: list[ChannelDocument] = Field(default_factory=list, max_length=100)


class ChannelQueuedMessage(_Wire):
    """A reply that waits until the agent finished its turn."""

    id: _Id
    content: str
    occurred_at: datetime


class ChannelActivity(_Wire):
    """One tool call of the running turn: what kind of tool, and how it went."""

    # The name of a tool that every Cognis has, or ``tool`` for one that the owner connected.
    name: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")]
    status: Literal["running", "complete", "failed"]
    started_at: datetime | None = None
    duration_ms: Annotated[int, Field(ge=0)] | None = None


class ChannelView(_Wire):
    """Everything that the person sees of the chat now."""

    # A completed chat takes no replies and stays readable until it expires.
    status: Literal["active", "completed"]
    version: Annotated[int, Field(ge=1)]
    title: str
    agent_name: str
    # Changes with the picture; null without one. The picture is below ``/avatar``.
    agent_avatar: Annotated[str, Field(pattern=r"^[0-9a-f]{16}$")] | None = None
    expires_at: datetime
    can_reply: bool
    working: bool
    messages: list[ChannelMessage] = Field(max_length=MAX_SHOWN_MESSAGES)
    # True when older messages were left out.
    shortened: bool = False
    queued: list[ChannelQueuedMessage] = Field(default_factory=list, max_length=MAX_SHOWN_MESSAGES)
    activity: list[ChannelActivity] = Field(default_factory=list, max_length=MAX_ACTIVITY)


class ChannelReply(_Wire):
    """What the person writes. Sending it again with the same key changes nothing."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)

    content: Annotated[str, Field(min_length=1, max_length=MAX_REPLY_LENGTH)]
    client_message_id: Annotated[str, Field(min_length=1, max_length=128)]


class ChannelReceipt(_Wire):
    """The owner's instance has what the person sent, or did what they asked for."""

    status: Literal["accepted", "ended", "deleted"]
