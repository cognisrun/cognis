"""The closed set of Work board action kinds (Work board v2 contract §2).

One source of truth for the kinds a proposal may carry and the parameters of each.
``ui/src/lib/generated/work-actions.ts`` is generated from this module by
``scripts/generate_work_action_types.py``; a change bumps
``WORK_ACTION_KINDS_VERSION`` and regenerates in the same commit.
"""

from __future__ import annotations

from datetime import date, datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

WORK_ACTION_KINDS_VERSION = 2

Slug = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,39}$")]
Title = Annotated[str, Field(min_length=1, max_length=300)]
Text = Annotated[str, Field(min_length=1, max_length=8000)]
Key = Annotated[str, Field(min_length=1, max_length=512)]
Url = Annotated[str, Field(pattern=r"^https://\S+$", max_length=2000)]
TargetId = Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,39}$")]
LinkRole = Literal[
    "origin", "record", "thread", "message", "signal", "event", "document", "related"
]


class WorkActionKind(StrEnum):
    """Every action a Work board proposal can hold."""

    ITEM_CREATE = "item.create"
    ITEM_UPDATE = "item.update"
    ITEM_LINK = "item.link"
    ITEM_PLAN = "item.plan"
    PIPELINE_START = "pipeline.start"
    PROMISE_ADD = "promise.add"
    WATCH_ADD = "watch.add"
    RECORD_CREATE = "record.create"
    RECORD_UPDATE = "record.update"
    SOURCE_ACTION = "source.action"
    NOTE_WRITE = "note.write"
    MESSAGE_DRAFT = "message.draft"
    MESSAGE_SEND = "message.send"
    JOURNAL_CAPTURE = "journal.capture"


class _Params(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LinkRef(_Params):
    """An object in a source that a link points at."""

    system: Slug
    kind: Slug
    key: Key
    url: Url | None = None
    title: Title | None = None
    role: LinkRole = "origin"


class ItemCreateParams(_Params):
    """A new item; with ``link`` it starts with that link as its origin."""

    title: Title
    kind: Slug
    next_action: Title | None = None
    due_at: datetime | None = None
    priority: int | None = Field(default=None, ge=0, le=4)
    link: LinkRef | None = None


class ItemUpdateParams(_Params):
    """Change the planning facts of an item."""

    item_id: Key
    title: Title | None = None
    next_action: Title | None = None
    due_at: datetime | None = None
    priority: int | None = Field(default=None, ge=0, le=4)


class ItemLinkParams(_Params):
    """Attach a link to an existing item."""

    item_id: Key
    link: LinkRef


class ItemPlanParams(_Params):
    """Put an item on a day."""

    item_id: Key
    plan_day: date
    plan_rank: int | None = Field(default=None, ge=0)
    estimate_min: int | None = Field(default=None, ge=1, le=1440)


class PipelineStartParams(_Params):
    """Start a declared pipeline on an item with an authorization line."""

    item_id: Key
    pipeline: Slug
    authorize: list[Slug] = Field(default_factory=list, max_length=12)


class PromiseAddParams(_Params):
    """A promise: mine to someone, or theirs to me."""

    item_id: Key | None = None
    direction: Literal["mine", "theirs"]
    who: Title
    text: Title
    due_at: datetime | None = None
    link_key: Key | None = None


class WatchAddParams(_Params):
    """Tell me when a link reaches one of these states."""

    item_id: Key
    link_key: Key
    status_in: list[Slug] = Field(min_length=1, max_length=12)
    fail_on: list[Slug] = Field(default_factory=list, max_length=12)


class RecordCreateParams(_Params):
    """A new record in a records target; the target says what a record is."""

    item_id: Key | None = None
    title: Title
    body: Text


class RecordUpdateParams(_Params):
    """A change to an existing record."""

    item_id: Key | None = None
    record_key: Key
    change: Text


class SourceActionParams(_Params):
    """A verb a source declares (for example acknowledge), on some of its objects."""

    item_id: Key | None = None
    verb: Slug
    keys: list[Key] = Field(min_length=1, max_length=50)
    params: dict[str, str | int | bool] = Field(default_factory=dict, max_length=12)


class NoteWriteParams(_Params):
    """A note in a notes target."""

    item_id: Key | None = None
    title: Title
    body: Text


class MessageParams(_Params):
    """A message in a chat or mail target."""

    item_id: Key | None = None
    to: Title
    text: Text
    in_reply_to: Key | None = None


class JournalCaptureParams(_Params):
    """An open loop captured into a Journal target."""

    item_id: Key | None = None
    text: Title
    due_at: datetime | None = None


WORK_ACTION_PARAMS: dict[WorkActionKind, type[_Params]] = {
    WorkActionKind.ITEM_CREATE: ItemCreateParams,
    WorkActionKind.ITEM_UPDATE: ItemUpdateParams,
    WorkActionKind.ITEM_LINK: ItemLinkParams,
    WorkActionKind.ITEM_PLAN: ItemPlanParams,
    WorkActionKind.PIPELINE_START: PipelineStartParams,
    WorkActionKind.PROMISE_ADD: PromiseAddParams,
    WorkActionKind.WATCH_ADD: WatchAddParams,
    WorkActionKind.RECORD_CREATE: RecordCreateParams,
    WorkActionKind.RECORD_UPDATE: RecordUpdateParams,
    WorkActionKind.SOURCE_ACTION: SourceActionParams,
    WorkActionKind.NOTE_WRITE: NoteWriteParams,
    WorkActionKind.MESSAGE_DRAFT: MessageParams,
    WorkActionKind.MESSAGE_SEND: MessageParams,
    WorkActionKind.JOURNAL_CAPTURE: JournalCaptureParams,
}

# The target type each kind acts in (contract §3); ``board`` is implicit. A source
# that declares actions is the target ``source:<source id>`` of type ``source``.

WORK_ACTION_TARGET_TYPES: dict[WorkActionKind, tuple[str, ...]] = {
    WorkActionKind.ITEM_CREATE: ("board",),
    WorkActionKind.ITEM_UPDATE: ("board",),
    WorkActionKind.ITEM_LINK: ("board",),
    WorkActionKind.ITEM_PLAN: ("board",),
    WorkActionKind.PIPELINE_START: ("board",),
    WorkActionKind.PROMISE_ADD: ("board",),
    WorkActionKind.WATCH_ADD: ("board",),
    WorkActionKind.RECORD_CREATE: ("records",),
    WorkActionKind.RECORD_UPDATE: ("records",),
    WorkActionKind.SOURCE_ACTION: ("source",),
    WorkActionKind.NOTE_WRITE: ("notes",),
    WorkActionKind.MESSAGE_DRAFT: ("chat", "mail"),
    WorkActionKind.MESSAGE_SEND: ("chat", "mail"),
    WorkActionKind.JOURNAL_CAPTURE: ("journal",),
}
