"""What two instances agree on about a shared project (spec section 12).

The owner's instance builds these models and the member's instance checks them, so both sides
of the contract have the same shape and limits. They hold no email address and no ID of a
session, turn or tool call, and nothing about schedules, sources, workflows or executors.

A document is named by the ID of its first revision. Everything about it is asked for below
``DOCUMENTS_PATH``, with ``<grant>-<document>`` in the place of the grant.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from cognis.core.a2a.messages import MAX_CHOICE_NUMBER
from cognis.core.federation.events import RESOURCE_ID_PATTERN
from cognis.models.artifact import SHARED_CONTENT_ID_PATTERN

PROJECTS_PATH = "/federation/v1/projects"

PAGE_SIZE = 50
MAX_PEOPLE = 500
MAX_AGENTS = 200
MAX_FILES = 100
MAX_CURSOR_LENGTH = 200
MAX_DESCRIPTION_LENGTH = 20_000
MAX_AGENT_DESCRIPTION_LENGTH = 2_000
# Of one choice about a person's own chats.
MAX_OWN_CHATS = 100
# A page of messages ends before this, unless one message alone is longer. That one is cut.
MAX_MESSAGE_PAGE_BYTES = 2 * 1024 * 1024
MAX_RESULT_BYTES = 1024 * 1024
MAX_VIEW_BYTES = 16 * 1024 * 1024

ProjectPart = Literal["project", "documents", "chats", "tasks"]
Role = Literal["owner", "manager", "member", "viewer"]

_Id = Annotated[str, Field(pattern=RESOURCE_ID_PATTERN)]
_DocumentId = Annotated[str, Field(pattern=rf"^{SHARED_CONTENT_ID_PATTERN}$")]
_Picture = Annotated[str, Field(pattern=r"^[0-9a-f]{16}$")]
_Cursor = Annotated[str, Field(min_length=1, max_length=MAX_CURSOR_LENGTH)]


class _Wire(BaseModel):
    # Unknown members are ignored, so a newer instance can add some.
    model_config = ConfigDict(frozen=True, extra="ignore", hide_input_in_errors=True)


class ProjectPerson(_Wire):
    """Somebody in the project, wherever their account is."""

    handle: str
    name: str


class ProjectMember(ProjectPerson):
    """Somebody in the project with their role."""

    role: Role


class ProjectAgent(_Wire):
    """An agent that the person may use in the project."""

    agent_id: _Id
    name: str
    description: str | None = None
    # Changes with the picture; null without one. It is below ``/agents/{id}/picture``.
    picture: _Picture | None = None
    owner: ProjectPerson


class ProjectOverview(_Wire):
    """The project itself, and who is in it."""

    name: str
    description: str | None = None
    # The role of the person who asks.
    role: Literal["member", "viewer"]
    # Changes with the picture; null without one. It is below ``/picture``.
    picture: _Picture | None = None
    people: list[ProjectMember] = Field(max_length=MAX_PEOPLE)
    # Empty for a viewer.
    agents: list[ProjectAgent] = Field(default_factory=list, max_length=MAX_AGENTS)
    created_at: datetime


class ProjectDocument(_Wire):
    """A document of the project, or one that a shared chat or task shows."""

    document_id: _DocumentId
    kind: Literal["deliverable", "file"]
    title: str
    # ``rich``, ``markdown`` and so on for a deliverable, the media type for a file.
    format: str
    size_bytes: Annotated[int, Field(ge=0)] | None = None
    revision: Annotated[int, Field(ge=1)] = 1
    # What the person may do with it besides reading: ``comment`` and ``act``.
    capabilities: list[str] = Field(default_factory=list, max_length=10)
    updated_at: datetime


class ProjectDocumentPage(_Wire):
    """Documents, the most recently changed first."""

    items: list[ProjectDocument] = Field(max_length=PAGE_SIZE)
    next_cursor: _Cursor | None = None


class ProjectFile(_Wire):
    """A document that a message shows."""

    # Null when the person cannot read it, for example because it was deleted.
    document_id: _DocumentId | None = None
    title: str


class ProjectChat(_Wire):
    """A chat of the project that its author shares with everybody in it."""

    chat_id: _Id
    title: str
    author: ProjectPerson
    agent_name: str
    created_at: datetime
    last_message_at: datetime | None = None
    # Set when the person who asks wrote it: only they see it when it is private.
    visibility: Literal["private", "project"] = "project"
    is_mine: bool = False
    # Only for their own: what their A2A client calls the conversation.
    context_id: _Id | None = None


class ProjectChatPage(_Wire):
    """Chats, the most recently used first."""

    items: list[ProjectChat] = Field(max_length=PAGE_SIZE)
    next_cursor: _Cursor | None = None


class OwnChats(_Wire):
    """Chats that the person who asks has with agents of the project.

    Each is named by its context, or by the ID of a message whose answer never arrived.
    """

    chats: list[_Id] = Field(max_length=MAX_OWN_CHATS)


class OwnChatsVisibility(OwnChats):
    """Who in the project shall see them. The answer names those that exist."""

    visibility: Literal["private", "project"]
    # A chat keeps the choice with the highest number (``cognis.core.a2a.messages.ChatChoice``).
    number: int = Field(ge=1, le=MAX_CHOICE_NUMBER)


class ProjectLeave(_Wire):
    """The person leaves, and nobody else in the project shall see their chats any more."""

    make_private: Literal[True]


class ProjectMessage(_Wire):
    """One message of a chat, without how the agent came to it."""

    id: _Id
    role: Literal["user", "assistant"]
    content: str
    created_at: datetime | None = None
    files: list[ProjectFile] = Field(default_factory=list, max_length=MAX_FILES)


class ProjectChatView(_Wire):
    """A chat with some of its messages, the oldest first."""

    chat: ProjectChat
    messages: list[ProjectMessage] = Field(max_length=2 * PAGE_SIZE)
    # Asks for the messages before these.
    older_cursor: _Cursor | None = None


class ProjectTask(_Wire):
    """A task of the project that its creator shares with everybody in it."""

    task_id: _Id
    title: str
    status: Annotated[str, Field(pattern=r"^[a-z_]{1,40}$")]
    author: ProjectPerson
    agent_name: str | None = None
    created_at: datetime
    updated_at: datetime
    completed_at: datetime | None = None
    # Not in a list, because it can be long.
    summary: str | None = None


class ProjectTaskPage(_Wire):
    """Tasks, the most recently changed first."""

    items: list[ProjectTask] = Field(max_length=PAGE_SIZE)
    next_cursor: _Cursor | None = None


class ProjectTaskView(_Wire):
    """A task with what it is about and what came of it."""

    task: ProjectTask
    description: str | None = None
    # The documents that the task made, the final one first.
    documents: list[ProjectDocument] = Field(default_factory=list, max_length=MAX_FILES)


class ProjectChange(_Wire):
    """Which parts of the project changed. The reader then asks for them."""

    parts: list[ProjectPart] = Field(max_length=4)
    # The chat or task that changed, when it is a single one that the person can read.
    chat_id: _Id | None = None
    task_id: _Id | None = None
