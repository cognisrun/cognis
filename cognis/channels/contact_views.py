"""What the recipient of an in-app chat sees of it.

The same shape serves a chat with an agent here and one with an agent of another instance.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

from cognis.core.federation.people import RemotePerson


class AppContactAttachment(BaseModel):
    """A delivered attachment, without sender-side grant metadata."""

    artifact_id: str
    filename: str
    href: str
    kind: str = "file"
    mime_type: str = "application/octet-stream"
    size_bytes: int = 0
    app_delivery_id: str | None = None


class AppContactDeliverable(BaseModel):
    """A sent deliverable revision; opening it applies normal document access."""

    deliverable_id: str
    lineage_id: str
    revision: int
    title: str | None = None
    format: str


class ForeignContactFile(BaseModel):
    """A file or document that came with a message from another instance."""

    # The incoming item through which the document opens. Null while there is none.
    item_id: str | None = None
    title: str
    size_bytes: int | None = None
    # Whether ``href`` can be shown as a picture.
    picture: bool = False
    # Where the bytes are. Null for a document that only opens.
    href: str | None = None


class AppContactMessage(BaseModel):
    """One participant-visible transport message."""

    id: str
    direction: Literal["incoming", "outgoing"]
    content: str
    occurred_at: datetime
    attachments: list[AppContactAttachment] = Field(default_factory=list)
    deliverables: list[AppContactDeliverable] = Field(default_factory=list)
    # Only in a chat with an agent of another instance, instead of the two above.
    files: list[ForeignContactFile] = Field(default_factory=list)


class AppContactQueuedMessage(BaseModel):
    """A participant reply held until the agent finishes its current turn."""

    id: str
    content: str
    occurred_at: datetime


class AppContactView(BaseModel):
    """Recipient-only view; no controller, session, tool, or resource grants."""

    id: str
    conversation_id: str | None = None
    agent_name: str
    agent_avatar_url: str | None = None
    # Who the agent acts for: an account here, or a person on another instance.
    sender_email: str | None = None
    sender: RemotePerson | None = None
    sender_disabled: bool = False
    title: str
    state: str
    expires_at: datetime | None = None
    can_reply: bool = False
    blocked: bool = False
    main_conversation_id: str | None = None
    messages: list[AppContactMessage] = Field(default_factory=list)
    # True when older messages of a long chat were left out.
    shortened: bool = False
    working: bool = False
    queued: list[AppContactQueuedMessage] = Field(default_factory=list)
