"""What instances tell each other: events, resource metadata, people (spec 6.5, 4.3, 13).

Events and metadata are content-free pointers. An event only says that something changed;
the receiver then reads the resource's metadata, or the person's profile, from its owner.
"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Self

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator

from cognis.core.federation.identity import USERNAME_FORMAT

EVENTS_PATH = "/federation/v1/events"
RESOURCES_PATH = "/federation/v1/resources"
PROFILES_PATH = "/federation/v1/profiles"
GRANTS_PATH = "/federation/v1/grants"
DIRECTORY_PATH = "/federation/v1/directory"
MAX_EVENT_BYTES = 4 * 1024
# Error code of the 400 that means: this event will never be accepted, do not repeat it.
INVALID_EVENT_CODE = "invalid_event"
MAX_METADATA_BYTES = 16 * 1024
MAX_PROFILE_BYTES = 16 * 1024
# How many people one answer of the directory holds, and what the asking side reads of it.
DIRECTORY_PAGE_SIZE = 100
MAX_DIRECTORY_BYTES = 512 * 1024

# Also a path segment of signed requests, so it needs no escaping and is never "." or "..".
RESOURCE_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$"
_ResourceId = Annotated[str, Field(pattern=RESOURCE_ID_PATTERN)]
_EventId = Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{16,64}$")]
_Username = Annotated[str, Field(pattern=rf"^{USERNAME_FORMAT.pattern}$")]
# The largest value a BIGINT column holds.
_Version = Annotated[int, Field(ge=1, le=2**63 - 1)]
_Token = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,31}$")]
# Its owner chose it, so it can hold anything that a line can. The reader encodes it.
_AgentId = Annotated[str, Field(pattern=r"^[^\x00-\x1f\x7f]{1,255}$")]
# Longer than what is kept, because the receiver cleans and shortens text itself.
_Name = Annotated[str, Field(max_length=400)]


class EventKind(StrEnum):
    """What happened."""

    RESOURCE_UPDATED = "resource.updated"
    PROFILE_UPDATED = "profile.updated"
    # Something passing, such as an agent at work. The resource's version stays what it was,
    # so there is no metadata to read. Neither side stores or repeats it.
    RESOURCE_ACTIVITY = "resource.activity"


class ResourceType(StrEnum):
    """What an event is about."""

    GRANT = "grant"
    CHANNEL = "channel"
    A2A_TASK = "a2a_task"
    # Only in ``profile.updated``; the resource ID is the person's username.
    PROFILE = "profile"


class ResourceStatus(StrEnum):
    """Whether the other side may still use a resource. Only ``active`` can change."""

    ACTIVE = "active"
    DECLINED = "declined"
    REVOKED = "revoked"
    ENDED = "ended"


class _Wire(BaseModel):
    # Unknown members are ignored, so a newer instance can add some.
    model_config = ConfigDict(strict=True, frozen=True, extra="ignore", hide_input_in_errors=True)


class FederationEvent(_Wire):
    """One signed notice from the instance that owns the resource."""

    event_id: _EventId
    kind: Annotated[EventKind, Field(strict=False)]
    resource_type: Annotated[ResourceType, Field(strict=False)]
    resource_id: _ResourceId
    # Who on the receiving instance it concerns; None for a profile.
    recipient: _Username | None = None
    version: _Version

    @model_validator(mode="after")
    def _names_a_recipient_or_a_profile(self) -> Self:
        profile = self.kind is EventKind.PROFILE_UPDATED
        if profile != (self.resource_type is ResourceType.PROFILE):
            raise ValueError("kind and resource_type do not belong together")
        if profile != (self.recipient is None):
            raise ValueError("a resource has a recipient and a profile has none")
        return self


class ResourceMetadata(_Wire):
    """The current state of a resource, as its owner tells the person it concerns.

    The owner serializes this model, so it must shorten and clean a title first.
    """

    status: Annotated[ResourceStatus, Field(strict=False)]
    version: _Version
    # What the resource is to a person, such as "document" or "project".
    kind: _Token
    # One line of plain text. The receiver escapes it and marks where it came from. Empty
    # when access ended: the receiver keeps the title it has.
    title: Annotated[str, Field(max_length=300, pattern=r"^[^\x00-\x1f\x7f]*$")]
    owner_handle: Annotated[str, Field(max_length=400)]
    # What the owner is called, so that receiving a share needs no profile request, which
    # only people who exist would cause. Empty when the owner's account is gone.
    owner_name: _Name
    capabilities: list[_Token] = Field(max_length=16)
    # For an agent, its ID in the paths of the owner's A2A API. Nothing else names it there.
    # Null for every other kind, and once access ended.
    agent_id: _AgentId | None = None
    # Only for a chat: when its newest message was sent. Tells a message from other changes.
    last_message_at: Annotated[AwareDatetime | None, Field(strict=False)] = None
    # Only for a project: when the last task ended whose result its members are told about.
    last_result_at: Annotated[AwareDatetime | None, Field(strict=False)] = None


class FederatedProfile(_Wire):
    """Everything another instance may know about a person here, or the reverse."""

    handle: Annotated[str, Field(max_length=400)]
    display_name: _Name
    bio: Annotated[str, Field(max_length=2000)] | None = None
    # Whether there is an avatar, at a fixed path below the profile. Never a URL.
    avatar: bool
    # ``@name@domain`` that the person claims. It counts only once its domain names them.
    short_handle: Annotated[str, Field(max_length=400)] | None = None
    version: _Version


class DirectoryPage(_Wire):
    """Some of the people whom an instance lists for the instances that it trusts."""

    people: Annotated[list[FederatedProfile], Field(max_length=DIRECTORY_PAGE_SIZE)]
    # Whether others come after the last one here.
    more: bool
