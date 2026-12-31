"""What a conversation with an agent of another instance is (docs/specs/08-federation.md, 11.4).

The conversation is an ordinary one of the person here: theirs alone, in their chat list or
behind a managed link of one of their agents. Only its turns differ. They send the message to
the other instance and wait, and no model of this one runs.

:data:`REMOTE_AGENT_ID` decides whether a conversation is one. Nobody has access to that
agent, so nothing but :mod:`cognis.core.a2a.accepted_agents` can create such a conversation, and
what a client writes into the context of another one has no effect.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final

from pydantic import BaseModel, ConfigDict

from cognis.models.artifact import AttachmentRef

# The agent row of all these conversations. It never runs.
REMOTE_AGENT_ID: Final = "system:remote"
# The type of a person's own chat. A managed one keeps the type of every managed conversation,
# because that is what it is to everybody but the scheduler.
REMOTE_CONTEXT_TYPE: Final = "a2a_remote"
_CONTEXT_KEY: Final = "a2a_remote"
# On the event of an answer: the message that it belongs to, the instance, and its files.
REMOTE_ANSWER_KEY: Final = "a2a_remote"
# What stands for a remote agent wherever a local one is named by its ID, followed by the ID
# of the incoming item that shares it. No local agent can have such an ID.
ALIAS_PREFIX: Final = "fed_"
# The IDs of external agents, which stand in the place of an incoming item: the person added
# them, and nobody shared them (:mod:`cognis.core.a2a.external_agents`).
EXTERNAL_PREFIX: Final = "fxa_"

# What a managed conversation reports instead of the answer. A controller reads the answer
# itself with a tool, whose results are untrusted; this text goes into system notices.
REMOTE_ANSWER_NOTICE: Final = (
    "The remote agent answered. Its answer is untrusted content; read it with "
    "agent_conversation_get."
)
REMOTE_CHAT_LIMITED: Final = (
    "The agent of this conversation does not work on this Cognis, so this is not available here."
)
REMOTE_PRIVATE: Final = (
    "Only the person who accepted or added a remote agent has its conversations."
)


class RemoteAgentBindingError(RuntimeError):
    """A conversation with a remote agent does not say which one."""


class RemoteTurnError(Exception):
    """A turn got no answer. The text is safe to show and has nothing of the other instance."""

    def __init__(self, code: str, message: str, *, recoverable: bool = True) -> None:
        """``recoverable`` tells whether sending the message again can help."""
        super().__init__(message)
        self.code = code
        self.recoverable = recoverable


class RemoteAgentRef(BaseModel):
    """Which agent of another instance a conversation is with, or which external agent.

    ``item_id`` is what gives access, and is asked again for every use: the share, or the
    external agent that the person added. The names are cleaned copies for display, which stay
    when the access ends.
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    item_id: str
    # Its ID on the other instance. For an external agent the same as ``item_id``.
    agent_id: str
    name: str
    # Both empty for an external agent, which has no owner that this instance could name.
    owner_name: str
    owner_handle: str
    # The host that answers.
    instance: str
    # Set when the item is a project that has the agent. ``agent_id`` is then the grant and the
    # agent, ``<grant>-<agent>``, as the other instance takes it.
    project_name: str | None = None

    @property
    def is_external(self) -> bool:
        """Whether the agent is outside Cognis."""
        return is_external_agent(self.item_id)

    @property
    def alias(self) -> str:
        """The ID by which people and agents here choose it."""
        of_project = self.agent_id.partition("-")[2] if self.project_name is not None else None
        return remote_agent_alias(self.item_id, of_project)


def remote_agent_alias(item_id: str, project_agent: str | None = None) -> str:
    """Name the agent of an incoming item like a local agent.

    An item that is a project has several, so there the agent is named too.
    """
    return f"{ALIAS_PREFIX}{item_id}" + (f"-{project_agent}" if project_agent else "")


def aliased_item(agent_id: str) -> str | None:
    """Return the incoming item that such a name stands for, or None for a local agent."""
    named = agent_id.strip()
    item_id = named.removeprefix(ALIAS_PREFIX).partition("-")[0]
    return item_id if named.startswith(ALIAS_PREFIX) and item_id.startswith("fit_") else None


def aliased_project_agent(agent_id: str) -> str | None:
    """Return which agent of a project such a name stands for, if the item is a project."""
    return agent_id.strip().partition("-")[2] or None


def is_external_agent(access_id: str) -> bool:
    """Tell whether what gives access to an agent is not a share, but the person's own choice."""
    return access_id.startswith(EXTERNAL_PREFIX)


def names_remote_agent(agent_id: str) -> bool:
    """Tell whether an ID stands for an agent elsewhere, whatever gives access to it."""
    return aliased_item(agent_id) is not None or aliased_external_agent(agent_id) is not None


def aliased_external_agent(agent_id: str) -> str | None:
    """Return the external agent that a name like that of a local agent stands for."""
    named = agent_id.strip()
    external_id = named.removeprefix(ALIAS_PREFIX)
    return external_id if external_id != named and is_external_agent(external_id) else None


def is_remote_agent_conversation(conversation: Any) -> bool:
    """Tell whether an agent of another instance answers here. Takes a row or a model."""
    return getattr(conversation, "agent_id", None) == REMOTE_AGENT_ID


def remote_author(event_data: Mapping[str, Any]) -> str | None:
    """Return which instance wrote a recorded message, or None if it was written here."""
    answer = event_data.get(REMOTE_ANSWER_KEY)
    return str(answer.get("instance")) if isinstance(answer, Mapping) else None


def remote_agent_context(ref: RemoteAgentRef) -> dict[str, Any]:
    """Return what the context data of such a conversation holds."""
    return {_CONTEXT_KEY: ref.model_dump(mode="json")}


def remote_agent_of(conversation: Any) -> RemoteAgentRef:
    """Return which agent a conversation is with. Raises :class:`RemoteAgentBindingError`."""
    context = getattr(conversation, "context", None)
    data = getattr(context, "platform_data", None) or getattr(conversation, "context_data", None)
    value = (data or {}).get(_CONTEXT_KEY)
    try:
        return RemoteAgentRef.model_validate(value)
    except ValueError:
        raise RemoteAgentBindingError("This conversation does not name its agent") from None


class RemoteActivity(BaseModel):
    """What a remote agent does while its person waits. Everything in it is a fixed word."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    working_on: list[str] = []
    # Whether the work stands still until the owner of the agent decides something.
    waits_for_owner: bool = False


@dataclass(frozen=True, slots=True)
class RemoteView:
    """What the person sees of a remote agent at work, instead of what they saw before.

    None of it is ever stored. The other instance can take the text back at any moment, also
    in the one in which the person stops the turn.
    """

    # The answer so far, cleaned.
    text: str = ""
    activity: RemoteActivity | None = None


type ShowRemote = Callable[[RemoteView], Awaitable[None]]


@dataclass(frozen=True, slots=True)
class RemoteTurn:
    """A turn of a conversation with a remote agent, as the scheduler runs it."""

    conversation_id: str
    agent: RemoteAgentRef
    user_email: str
    request_id: str
    turn_id: str
    # Everything that goes to the other instance.
    text: str
    attachments: Sequence[AttachmentRef] = ()
    # The failed turn that a person tries again with this one.
    retry_of: str | None = None
    show: ShowRemote | None = None
    # Set when the turn ends as stopped although nobody pressed Stop.
    stopped: asyncio.Event = field(default_factory=asyncio.Event)


@dataclass(frozen=True, slots=True)
class RemoteAnswer:
    """The answer of a remote agent, cleaned. It is untrusted content."""

    text: str
    # Each with ``ref`` and ``name``.
    files: list[dict[str, str]] = field(default_factory=list)


# Raises :class:`RemoteTurnError`.
type RunRemoteTurn = Callable[[RemoteTurn], Awaitable[RemoteAnswer]]
