"""Item lists: `data_table` with `layout: "items"` and the `action_history` block.

An item list shows each row as an item the reader can act on in place. The app
declares which document action each gesture runs and which row columns prefill
its inputs; the viewer owns presentation, gestures, keys, optimistic updates and
undo. Every slot runs an ordinary document action under normal admission.
"""

from __future__ import annotations

import re
from typing import Annotated, Any, Literal

from pydantic import Field, TypeAdapter, field_validator, model_validator

from cognis.models.rich_actions import (
    ROW_PREFILL_INPUTS,
    ActionDefinition,
    DatetimeInput,
    EnumActionInput,
    NumberActionInput,
    RowActionWhen,
    TextActionInput,
)
from cognis.models.rich_data import NAME_PATTERN, Definition, Query
from cognis.rendering.chart_colors import CHART_HUE_TOKENS
from cognis.rendering.rich_visuals import RICH_ICON_SYMBOLS

Column = Annotated[str, Field(min_length=1, max_length=128)]

ITEM_SLOTS = (
    "done",
    "snooze",
    "plan",
    "priority",
    "edit",
    "decide",
    "delegate",
    "ask",
    "open",
    "track",
    "reopen",
    "drop",
)
# The row's priority, most urgent first; a row without one has none set.
ITEM_PRIORITIES = ("urgent", "high", "normal", "low")
SnoozePreset = Literal["hour", "evening", "morning", "next_week", "pick"]
SNOOZE_PRESETS: tuple[SnoozePreset, ...] = ("hour", "evening", "morning", "next_week", "pick")
PlanPreset = Literal["today", "this_week", "later"]
PLAN_PRESETS: tuple[PlanPreset, ...] = ("today", "this_week", "later")
_CLOCK = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")


class ItemSlot(Definition):
    """One gesture: the action it runs and the row columns that prefill its inputs."""

    run: str = Field(pattern=NAME_PATTERN)
    label: str | None = Field(default=None, min_length=1, max_length=60)
    inputs: dict[Annotated[str, Field(pattern=NAME_PATTERN)], Column] = Field(
        default_factory=dict, max_length=24
    )
    when: RowActionWhen | None = None
    # Mapped inputs a form sends from the row unchanged instead of showing, such as a version
    # the action checks; the input mapped to the row key is always sent this way.
    fixed: list[Annotated[str, Field(pattern=NAME_PATTERN)]] = Field(
        default_factory=list, max_length=24, exclude_if=lambda value: not value
    )

    @model_validator(mode="after")
    def _fixed_inputs_are_mapped(self) -> ItemSlot:
        unmapped = [name for name in self.fixed if name not in self.inputs]
        if unmapped:
            raise ValueError(f"item fixed inputs {unmapped!r} must be mapped in inputs")
        return self


class ParamRef(Definition):
    """A document param whose current value is a 24-hour `HH:MM` clock."""

    param: str = Field(pattern=NAME_PATTERN)


Clock = Annotated[str, Field(pattern=_CLOCK.pattern)] | ParamRef


class SnoozeSlot(ItemSlot):
    """Snooze with presets resolved in the document timezone into `until_input`."""

    until_input: str = Field(pattern=NAME_PATTERN)
    presets: list[SnoozePreset] = Field(
        default_factory=lambda: list(SNOOZE_PRESETS), min_length=1, max_length=5
    )
    morning: Clock = "09:00"
    evening: Clock = "19:00"

    @field_validator("presets")
    @classmethod
    def unique_presets(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("snooze presets must be unique")
        return value


class PlanSlot(ItemSlot):
    """Plan the row for a day: today, this week or later, resolved in the document timezone.

    `day_input` receives the planned day as `YYYY-MM-DD` (today's date, or the Monday of the
    current week for this week) and an empty text for later; `preset_input`, when declared,
    receives the preset name.
    """

    day_input: str = Field(pattern=NAME_PATTERN)
    preset_input: str | None = Field(default=None, pattern=NAME_PATTERN)
    presets: list[PlanPreset] = Field(
        default_factory=lambda: list(PLAN_PRESETS), min_length=1, max_length=3
    )
    # Also offer this many days from today as drop and Move to targets; `preset_input` then
    # receives `day` for a specific day.
    days: int = Field(default=0, ge=0, le=14)

    @field_validator("presets")
    @classmethod
    def unique_presets(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("plan presets must be unique")
        return value


class PrioritySlot(ItemSlot):
    """Set the row's priority: `priority_input` receives one of ITEM_PRIORITIES, or an empty
    text to clear the person's choice."""

    priority_input: str = Field(pattern=NAME_PATTERN)


class ItemOrder(ItemSlot):
    """Manual order: rows sort by `rank_column` ascending; a move runs `run` with the new rank."""

    rank_column: Column
    rank_input: str = Field(pattern=NAME_PATTERN)


class MoveTarget(Definition):
    """A value a row can be moved to (a lane, a state, an owner) and how it reads."""

    value: str = Field(min_length=1, max_length=128)
    label: str = Field(min_length=1, max_length=60)
    # An owner target reads as a person or an agent.
    kind: Literal["person", "agent"] | None = None


def _unique_targets(targets: list[MoveTarget]) -> None:
    values = [target.value for target in targets]
    if len(set(values)) != len(values):
        raise ValueError("move target values must be unique")


class ItemMove(ItemSlot):
    """Moving a row to another group: runs `run` with the group's value in `value_input`.

    The groups the rows show are targets; `targets` adds values offered even while no row has
    them (an empty lane) and gives them labels.
    """

    value_input: str = Field(pattern=NAME_PATTERN)
    targets: list[MoveTarget] = Field(
        default_factory=list, max_length=24, exclude_if=lambda value: not value
    )

    @model_validator(mode="after")
    def _targets(self) -> ItemMove:
        _unique_targets(self.targets)
        return self


class ItemReceive(ItemSlot):
    """Rows moved here from another item list of the document run `run`.

    `inputs` map the moved row's columns, so lists that pass rows share their row shape;
    `value_input` with `value` adds this list's own value (its day, state or owner).
    """

    value_input: str | None = Field(default=None, pattern=NAME_PATTERN)
    value: str | None = Field(default=None, min_length=1, max_length=128)

    @model_validator(mode="after")
    def _value(self) -> ItemReceive:
        if (self.value_input is None) != (self.value is None):
            raise ValueError("item receive needs both value_input and value, or neither")
        return self


class DelegateSlot(ItemSlot):
    """Hand the row over; with `targets`, to the chosen owner in `target_input`."""

    target_input: str | None = Field(default=None, pattern=NAME_PATTERN)
    targets: list[MoveTarget] = Field(
        default_factory=list, max_length=12, exclude_if=lambda value: not value
    )

    @model_validator(mode="after")
    def _targets(self) -> DelegateSlot:
        if (self.target_input is None) != (not self.targets):
            raise ValueError("item delegate needs both target_input and targets, or neither")
        _unique_targets(self.targets)
        return self


class GroupChoice(ItemSlot):
    """Buttons for a whole group: `options_column` of its first row holds `[{value, label, count?}]`.

    A button runs `run` with the first row's `inputs` and its value in `choice_input`. `count` is
    how many rows it acts on; the button says so when the list shows fewer (a filter, a limit).
    On a phone a closed group offers them in its menu.
    """

    choice_input: str = Field(pattern=NAME_PATTERN)
    options_column: Column


class ItemGroup(Definition):
    """Rows grouped by the value of `column`, in the order the rows arrive."""

    column: Column
    # Shown in the group header after the group value, taken from the group's first row.
    header_columns: list[Column] = Field(default_factory=list, max_length=3)
    # Groups start collapsed; the reader's own choice per group is kept on the device.
    collapsed: bool = False
    # A group whose first row has this column true is one line (header and count) in
    # static renderings (page, PDF, text); the live list still opens it.
    summary_column: Column | None = None
    # The id of a page of the document that shows the group in full, from the group's first
    # row; its header links there when the document has that page.
    page_column: Column | None = None
    # That page opens with this document param set to `page_value_column` of the first row.
    page_param: str | None = Field(
        default=None, pattern=NAME_PATTERN, exclude_if=lambda value: value is None
    )
    page_value_column: Column | None = Field(default=None, exclude_if=lambda value: value is None)
    # Buttons in the group's header that act on the whole group.
    choose: GroupChoice | None = Field(default=None, exclude_if=lambda value: value is None)
    # Rows dragged onto a group, or moved there with Move to, take its value.
    move: ItemMove | None = None
    # "columns" lays the groups out side by side as a board (the move targets lead the
    # order, empty ones included); "list" stacks them.
    layout: Literal["list", "columns"] = Field(
        default="list", exclude_if=lambda value: value == "list"
    )
    # Splits the board's rows into swimlanes by this column's value, each with every column.
    lane_column: Column | None = None
    # A board opens scrolled past this group where one column fills most of the screen (a
    # phone), until the reader scrolls it; the column they left it at is kept on the device.
    start_after: str | None = Field(
        default=None, min_length=1, max_length=128, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def _lanes_need_columns(self) -> ItemGroup:
        if self.start_after and self.layout != "columns":
            raise ValueError('item group start_after needs layout "columns"')
        if self.lane_column and self.layout != "columns":
            raise ValueError('item group lane_column needs layout "columns"')
        if (self.page_param is None) != (self.page_value_column is None):
            raise ValueError("item group needs both page_param and page_value_column, or neither")
        if self.page_param and not self.page_column:
            raise ValueError("item group page_param needs page_column")
        return self


class DecideSlot(ItemSlot):
    """Decide: one button per option of the row; the choice goes to `choice_input`."""

    choice_input: str | None = Field(default=None, pattern=NAME_PATTERN)
    options_column: Column | None = None

    @model_validator(mode="after")
    def check_options(self) -> DecideSlot:
        if (self.choice_input is None) != (self.options_column is None):
            raise ValueError("decide needs both choice_input and options_column, or neither")
        return self


class ItemKind(Definition):
    """How one value of `kind_column` reads: its label, icon and theme hue."""

    label: str = Field(min_length=1, max_length=40)
    icon: str | None = None
    hue: str | None = None

    @field_validator("icon")
    @classmethod
    def known_icon(cls, value: str | None) -> str | None:
        if value is not None and value not in RICH_ICON_SYMBOLS:
            raise ValueError(f"kind icon must be one of {', '.join(sorted(RICH_ICON_SYMBOLS))}")
        return value

    @field_validator("hue")
    @classmethod
    def known_hue(cls, value: str | None) -> str | None:
        if value is not None and value not in CHART_HUE_TOKENS:
            raise ValueError(f"kind hue must be one of {', '.join(CHART_HUE_TOKENS)}")
        return value


class ItemSource(Definition):
    """Where the item came from: a label, an optional link and an optional kind."""

    label_column: Column
    url_column: Column | None = None
    kind_column: Column | None = None
    # A named icon of the icon set, an image of the list's image column (by its ref) or an
    # https image; without one the row shows the label's initial.
    icon_column: Column | None = None
    # The source's picture leads the row in place of the done control (a list of sources).
    lead: bool = Field(default=False, exclude_if=lambda value: not value)


DETAIL_SECTIONS_PATH = "item.detail.sections"


class ItemNoteAdd(ItemSlot):
    """Saves what the person wrote in the note field as `text_input`."""

    text_input: str = Field(pattern=NAME_PATTERN)


class ItemNoteChange(Definition):
    """An action on one saved note, named by `id_input`."""

    run: str = Field(pattern=NAME_PATTERN)
    id_input: str = Field(pattern=NAME_PATTERN)


class ItemNoteEdit(ItemNoteChange):
    """Replaces a saved note's text."""

    text_input: str = Field(pattern=NAME_PATTERN)


class ItemNotes(Definition):
    """The notes of an item: one text field and the list of what was written.

    `list_column` holds `[{id, text, author, at, edited}]`, or that list as JSON text.

    The server sends the notes only to the document's owner and its project's members
    (`item_notes_for`); link readers, single grants and exports get none.
    """

    list_column: Column
    # The notes' text for the page's search, kept from the same readers.
    search_column: Column | None = None
    # One line under the field on who can read the notes.
    hint: str | None = Field(default=None, min_length=1, max_length=200)
    add: ItemNoteAdd
    edit: ItemNoteEdit | None = None
    delete: ItemNoteChange | None = None

    @model_validator(mode="before")
    @classmethod
    def _without_sending(cls, value: Any) -> Any:
        """Documents of Work board 0.2.34 and 0.2.35 also say how a note is sent; ignored
        so that such a board works until it is updated (see ``person_only``)."""
        if not isinstance(value, dict):
            return value
        return {
            name: item
            for name, item in value.items()
            if name not in {"targets_column", "send", "retry"}
        }


class ItemDetail(Definition):
    """The detail sheet: extra fields, an editable note, the item's history and sections."""

    columns: list[Column] = Field(default_factory=list, max_length=12)
    notes_column: Column | None = None
    # A row field holding a list of {at, actor?, text} entries (or that list as JSON text).
    history_column: Column | None = None
    notes: ItemNotes | None = Field(default=None, exclude_if=lambda value: value is None)
    # The document param that holds the open item's key while its detail or page is shown.
    param: str | None = Field(default=None, pattern=NAME_PATTERN)
    # Data-bound blocks shown in the detail, evaluated with `param` set to the item's key.
    # Each is checked as a block of its own by the deliverable validator.
    sections: list[dict[str, Any]] = Field(
        default_factory=list, max_length=6, exclude_if=lambda value: not value
    )
    # A page of the document that shows the item in full, opened with `param` set.
    page: str | None = Field(default=None, min_length=1, max_length=64)

    @model_validator(mode="after")
    def _sections_and_page_need_param(self) -> ItemDetail:
        if (self.sections or self.page) and not self.param:
            raise ValueError("item detail sections and page need param")
        return self


def detail_section_blocks(block: dict[str, Any]) -> list[Any]:
    """The detail sections of an item list block (evaluated at `<block>.item.detail.sections`)."""
    if block.get("type") != "data_table" or not isinstance(block.get("item"), dict):
        return []
    detail = block["item"].get("detail")
    sections = detail.get("sections") if isinstance(detail, dict) else None
    return sections if isinstance(sections, list) else []


class ItemCapture(Definition):
    """Quick capture above the list: free text parsed for a date and time."""

    run: str = Field(pattern=NAME_PATTERN)
    text_input: str = Field(pattern=NAME_PATTERN)
    when_input: str | None = Field(default=None, pattern=NAME_PATTERN)
    kind_input: str | None = Field(default=None, pattern=NAME_PATTERN)
    placeholder: str | None = Field(default=None, min_length=1, max_length=80)


WORK_VERB_PATTERN = r"^[a-z][a-z0-9_]{0,31}$"
AgentId = Annotated[str, Field(min_length=1, max_length=128)]


class WorkVerb(Definition):
    """One way to start work on a row: a managed conversation or a workflow task."""

    id: str = Field(pattern=WORK_VERB_PATTERN)
    label: str = Field(min_length=1, max_length=60)
    mode: Literal["conversation", "task"]
    workflow: str | None = Field(default=None, min_length=1, max_length=128)
    # Checked again on the server row when work starts.
    when: RowActionWhen | None = None
    # The person says in their own words what to do: the text is required, the row shows no
    # button for it, and the brief asks for exactly that. Only a person starts it.
    request: bool = Field(default=False, exclude_if=lambda value: not value)
    # The document's actions the brief of a `request` names for changes in the document.
    actions: list[Annotated[str, Field(pattern=NAME_PATTERN)]] = Field(
        default_factory=list, max_length=16, exclude_if=lambda value: not value
    )

    @model_validator(mode="after")
    def _request_is_a_conversation(self) -> WorkVerb:
        if self.request and self.mode != "conversation":
            raise ValueError("a request work verb is a conversation")
        if self.actions and not self.request:
            raise ValueError("only a request work verb names actions")
        return self

    @model_validator(mode="after")
    def _workflow_matches_mode(self) -> WorkVerb:
        if (self.mode == "task") != (self.workflow is not None):
            raise ValueError("work verb mode task requires workflow; conversation takes none")
        return self


class WorkContext(Definition):
    """Row columns the server reads into the work's external item and brief."""

    # Defaults to the block's row_key.
    key_column: Column | None = None
    system_column: Column
    url_column: Column | None = None
    title_column: Column | None = None
    description_column: Column | None = None
    # The item's notes (ItemNotes.list_column): the brief carries them.
    notes_column: Column | None = Field(default=None, exclude_if=lambda value: value is None)
    fields: list[Column] = Field(default_factory=list, max_length=8)


DEFAULT_MAX_PARALLEL = 2
STAGE_ID_PATTERN = r"^[A-Za-z0-9_.:-]+$"


class WorkAgent(Definition):
    """An allowed agent and how many of its works from this list run at once (§9)."""

    id: AgentId
    max_parallel: int = Field(default=DEFAULT_MAX_PARALLEL, ge=1, le=20)


class WorkPipelineStage(Definition):
    """A stage of a pipeline as the start sheet offers it (docs/specs/work-board-v2.md §8)."""

    id: str = Field(min_length=1, max_length=64, pattern=STAGE_ID_PATTERN)
    label: str = Field(min_length=1, max_length=120)
    kind: Literal["agent", "gate", "watch", "communication", "action"]
    # False when a setup rule says `never` (§4): no start may authorize it.
    authorizable: bool = True


class WorkPipeline(Definition):
    """A pipeline a task verb can run instead of its own workflow (§8, §9)."""

    id: str = Field(pattern=WORK_VERB_PATTERN)
    label: str = Field(min_length=1, max_length=60)
    workflow: str = Field(min_length=1, max_length=128)
    # Defaults to the list's default agent; must be one of the allowed agents.
    agent: AgentId | None = None
    stages: list[WorkPipelineStage] = Field(min_length=1, max_length=12)
    # Stages a start authorizes when it names none.
    authorize_default: list[str] = Field(default_factory=list, max_length=12)
    # Checked again on the server row when work starts.
    when: RowActionWhen | None = None

    @model_validator(mode="after")
    def _stages(self) -> WorkPipeline:
        ids = [stage.id for stage in self.stages]
        if len(set(ids)) != len(ids):
            raise ValueError("pipeline stage ids must be unique")
        allowed = {stage.id for stage in self.stages if stage.authorizable}
        if not set(self.authorize_default) <= allowed:
            raise ValueError("authorize_default names a stage the pipeline cannot authorize")
        return self


class ItemWork(Definition):
    """Starting agent work on a row (`POST /deliverables/{lineage}/work`)."""

    verbs: list[WorkVerb] = Field(min_length=1, max_length=9)
    # Allowed agents (an ID, or an ID with its `max_parallel`); the first is the default.
    agents: list[AgentId | WorkAgent] = Field(min_length=1, max_length=4)
    pipelines: list[WorkPipeline] = Field(default_factory=list, max_length=8)
    # Show the row's first N verbs as buttons on the row; each opens the start sheet on it.
    inline: int = Field(default=0, ge=0, le=3, exclude_if=lambda value: value == 0)
    # A row field listing verb IDs (a list or JSON text): the row offers its verbs in that
    # order, the listed ones first. Each verb's `when` still decides whether it is offered.
    verbs_column: Column | None = None
    context: WorkContext
    on_finish: str | None = Field(default=None, pattern=NAME_PATTERN)

    @model_validator(mode="after")
    def _unique(self) -> ItemWork:
        if len({verb.id for verb in self.verbs}) != len(self.verbs):
            raise ValueError("work verb ids must be unique")
        if sum(verb.request for verb in self.verbs) > 1:
            raise ValueError("work may have one request verb")
        agent_ids = self.agent_ids()
        if len(set(agent_ids)) != len(agent_ids):
            raise ValueError("work agents must be unique")
        if len({pipeline.id for pipeline in self.pipelines}) != len(self.pipelines):
            raise ValueError("work pipeline ids must be unique")
        if any(p.agent is not None and p.agent not in agent_ids for p in self.pipelines):
            raise ValueError("a pipeline's agent must be one of the work agents")
        return self

    def verb(self, verb_id: str) -> WorkVerb | None:
        """The declared verb with this ID."""
        return next((verb for verb in self.verbs if verb.id == verb_id), None)

    def pipeline(self, pipeline_id: str) -> WorkPipeline | None:
        """The declared pipeline with this ID."""
        return next((item for item in self.pipelines if item.id == pipeline_id), None)

    def agent_ids(self) -> list[str]:
        """The allowed agent IDs in declared order."""
        return [agent if isinstance(agent, str) else agent.id for agent in self.agents]

    def max_parallel(self, agent_id: str) -> int:
        """How many works of this agent from this list run at once."""
        for agent in self.agents:
            if isinstance(agent, WorkAgent) and agent.id == agent_id:
                return agent.max_parallel
        return DEFAULT_MAX_PARALLEL


class ItemRun(Definition):
    """The rows are finished pieces of agent work: the detail shows the row's whole result and
    opens the conversation or task behind it."""

    # The work item ID, as `on_finish` records it (`work_id`).
    id_column: Column
    # The recorded result (Markdown), shown when the work itself is gone.
    result_column: Column
    # True where the recorded text ends before the result did.
    cut_column: Column | None = None


class ItemDeclaration(Definition):
    """How the rows of an item list read and which action each gesture runs."""

    title_column: Column
    # The rows are sentences to read (a summary): no done control or menu beside them, plain
    # group headings; a tap opens the detail, where the declared slots are.
    reading: bool = Field(default=False, exclude_if=lambda value: not value)
    kind_column: Column | None = None
    # One short line under the title, such as why the row matters now.
    note_column: Column | None = None
    # A short label that leads the meta line, such as why the row needs the reader.
    badge_column: Column | None = None
    # The row's own icon (a named icon) and hue, for a kind whose state shows in its
    # icon; each falls back to the kind's.
    icon_column: Column | None = None
    tint_column: Column | None = None
    # One of ITEM_PRIORITIES or empty, shown as a glyph before the title.
    priority_column: Column | None = None
    # Labels, icons and hues of the kind column's values; other values show as written.
    kinds: dict[Annotated[str, Field(min_length=1, max_length=64)], ItemKind] = Field(
        default_factory=dict, max_length=24
    )
    due_column: Column | None = None
    source: ItemSource | None = None
    # Work item IDs attached to the row; rendered by the live work card (later phase).
    work_column: Column | None = None
    # A row whose value here is true reads dimmed: its facts may be out of date.
    muted_column: Column | None = None
    # Who has the item now, whether that is a person or an agent, and who it waits on.
    holder_column: Column | None = None
    holder_kind_column: Column | None = None
    waiting_on_column: Column | None = None
    group: ItemGroup | None = None
    order: ItemOrder | None = None
    # Slots a selection of rows can run (one action run per row, one undo).
    bulk: list[Literal["done", "snooze", "plan", "priority", "drop"]] = Field(
        default_factory=list, max_length=5, exclude_if=lambda value: not value
    )
    detail: ItemDetail | None = None
    capture: ItemCapture | None = None
    # Show the first N rows; the reader expands the rest in place.
    limit: int | None = Field(default=None, ge=1, le=100)
    done: ItemSlot | None = None
    snooze: SnoozeSlot | None = None
    plan: PlanSlot | None = None
    priority: PrioritySlot | None = None
    edit: ItemSlot | None = None
    decide: DecideSlot | None = None
    delegate: DelegateSlot | None = None
    ask: ItemSlot | None = None
    open: ItemSlot | None = None
    # One tap: the item is already tracked elsewhere (a journal entry, a todo).
    track: ItemSlot | None = None
    # One tap: a closed item goes back to where it was.
    reopen: ItemSlot | None = None
    drop: ItemSlot | None = None
    work: ItemWork | None = None
    run: ItemRun | None = None
    receive: ItemReceive | None = None

    @model_validator(mode="after")
    def _bulk_slots_declared(self) -> ItemDeclaration:
        if len(set(self.bulk)) != len(self.bulk):
            raise ValueError("bulk slots must be unique")
        missing = [name for name in self.bulk if getattr(self, name) is None]
        if missing:
            raise ValueError(f"bulk slots {missing!r} must be declared")
        if self.holder_kind_column and not self.holder_column:
            raise ValueError("holder_kind_column needs holder_column")
        if self.priority and not self.priority_column:
            raise ValueError("the priority slot needs priority_column")
        return self

    def slots(self) -> dict[str, ItemSlot]:
        """The declared gesture slots by name."""
        return {name: slot for name in ITEM_SLOTS if (slot := getattr(self, name)) is not None}

    def columns(self) -> set[str]:
        """Every row column the item list reads."""
        names = {
            self.title_column,
            self.kind_column,
            self.note_column,
            self.badge_column,
            self.icon_column,
            self.tint_column,
            self.priority_column,
            self.due_column,
            self.work_column,
            self.muted_column,
            self.holder_column,
            self.holder_kind_column,
            self.waiting_on_column,
        }
        if self.group:
            names |= {self.group.column, *self.group.header_columns}
            if self.group.summary_column:
                names.add(self.group.summary_column)
            if self.group.lane_column:
                names.add(self.group.lane_column)
            if self.group.page_column:
                names.add(self.group.page_column)
            if self.group.page_value_column:
                names.add(self.group.page_value_column)
            if self.group.choose:
                names |= {*self.group.choose.inputs.values(), self.group.choose.options_column}
                if self.group.choose.when:
                    names.add(self.group.choose.when.column)
        # The receive slot maps the moved row's columns, which belong to the list it came from.
        for gesture in (self.order, self.group.move if self.group else None):
            if gesture:
                names |= set(gesture.inputs.values())
                if gesture.when:
                    names.add(gesture.when.column)
        if self.order:
            names.add(self.order.rank_column)
        if self.source:
            names |= {
                self.source.label_column,
                self.source.url_column,
                self.source.kind_column,
                self.source.icon_column,
            }
        if self.detail:
            names |= {*self.detail.columns, self.detail.notes_column, self.detail.history_column}
            if notes := self.detail.notes:
                names |= {notes.list_column, notes.search_column}
                names |= set(notes.add.inputs.values())
        for slot in self.slots().values():
            names |= set(slot.inputs.values())
            if slot.when:
                names.add(slot.when.column)
            if isinstance(slot, DecideSlot):
                names.add(slot.options_column)
        if self.work:
            context = self.work.context
            names |= {
                context.key_column,
                context.system_column,
                context.url_column,
                context.title_column,
                context.description_column,
                context.notes_column,
                *context.fields,
            }
            names |= {verb.when.column for verb in self.work.verbs if verb.when}
            names.add(self.work.verbs_column)
        return {name for name in names if name}


ITEM_ADAPTER: TypeAdapter[ItemDeclaration] = TypeAdapter(ItemDeclaration)


def validate_item_filter_actions(
    block: dict[str, Any], actions: dict[str, ActionDefinition]
) -> None:
    """Saving and removing a filter run at once, so the action may not need asking first."""
    for name in ("save", "remove"):
        if name in block:
            action = _slot_action(name, ItemSlot.model_validate(block[name]), actions)
            if action.confirm or action.chat:
                raise ValueError(f"item_filter {name} must run an action without confirm or chat")
            unfilled = [
                key
                for key, declared in action.inputs.items()
                if getattr(declared, "required", False) and key not in block[name]["inputs"]
            ]
            if unfilled:
                raise ValueError(f"item_filter {name} must fill the required inputs {unfilled!r}")


def validate_item_actions(
    item: ItemDeclaration,
    actions: dict[str, ActionDefinition],
    params: dict[str, Any],
    pages: set[str],
) -> None:
    """Check every slot against the declared actions, document params and pages."""
    if item.detail and item.detail.param:
        declared = params.get(item.detail.param)
        # Transient: opening an item keeps the list shown while its sections load.
        if (
            not isinstance(declared, dict)
            or declared.get("type") != "text"
            or declared.get("transient") is not True
        ):
            raise ValueError(
                f"item detail param {item.detail.param!r} must be a declared text param "
                "with transient: true"
            )
    if item.detail and item.detail.page and item.detail.page not in pages:
        raise ValueError(f"item detail page {item.detail.page!r} must be a declared page")
    if item.detail and item.detail.notes:
        notes = item.detail.notes
        _text_inputs("notes add", notes.add, _slot_action("notes add", notes.add, actions))
        for name, change in (("edit", notes.edit), ("delete", notes.delete)):
            if change is not None:
                changed = actions.get(change.run)
                if changed is None:
                    raise ValueError(
                        f"item notes {name} run {change.run!r} must name a declared action"
                    )
                _text_inputs(f"notes {name}", change, changed)
    for verb in item.work.verbs if item.work else []:
        unknown = [name for name in verb.actions if name not in actions]
        if unknown:
            raise ValueError(f"work verb {verb.id!r} names undeclared actions {unknown!r}")
    for bulk_name in item.bulk:
        bulk_action = actions.get(getattr(item, bulk_name).run)
        # A selection runs at once, one run per row: nothing may need asking per row first.
        if bulk_action is not None and (bulk_action.confirm or bulk_action.chat):
            raise ValueError(f"bulk slot {bulk_name!r} must run an action without confirm or chat")
    for name, slot in item.slots().items():
        action = _slot_action(name, slot, actions)
        for input_name in slot.fixed:
            # A form sends a fixed value as it is, which it can only do for text and numbers.
            if not isinstance(action.inputs.get(input_name), TextActionInput | NumberActionInput):
                raise ValueError(
                    f"item {name} fixed input {input_name!r} must be a text or number input "
                    f"of {slot.run!r}"
                )
        if isinstance(slot, SnoozeSlot):
            if not isinstance(action.inputs.get(slot.until_input), DatetimeInput):
                raise ValueError(
                    f"item snooze until_input {slot.until_input!r} must be a datetime "
                    f"input of {slot.run!r}"
                )
            for clock in (slot.morning, slot.evening):
                if isinstance(clock, ParamRef) and clock.param not in params:
                    raise ValueError(f"item snooze param {clock.param!r} must be declared")
        if (
            isinstance(slot, DecideSlot)
            and slot.choice_input
            and not isinstance(
                action.inputs.get(slot.choice_input), (TextActionInput, EnumActionInput)
            )
        ):
            raise ValueError(
                f"item decide choice_input {slot.choice_input!r} must be a text or "
                f"enum input of {slot.run!r}"
            )
        if isinstance(slot, PrioritySlot) and not isinstance(
            action.inputs.get(slot.priority_input), (TextActionInput, EnumActionInput)
        ):
            raise ValueError(
                f"item priority priority_input {slot.priority_input!r} must be a text or "
                f"enum input of {slot.run!r}"
            )
        if isinstance(slot, PlanSlot):
            if not isinstance(action.inputs.get(slot.day_input), TextActionInput):
                raise ValueError(
                    f"item plan day_input {slot.day_input!r} must be a text input of {slot.run!r}"
                )
            presets = [*slot.presets, *(["day"] if slot.days else [])]
            if slot.preset_input == slot.day_input:
                raise ValueError("item plan preset_input must differ from day_input")
            if slot.preset_input:
                _check_values("plan preset_input", slot.preset_input, presets, action, slot.run)
        if isinstance(slot, DelegateSlot) and slot.target_input:
            values = [target.value for target in slot.targets]
            _check_values("delegate target_input", slot.target_input, values, action, slot.run)
    if item.order is not None:
        order = item.order
        action = _slot_action("order", order, actions)
        rank = action.inputs.get(order.rank_input)
        # A move places a row between two neighbours, so the rank must take fractions.
        if not isinstance(rank, NumberActionInput) or rank.integer:
            raise ValueError(
                f"item order rank_input {order.rank_input!r} must be a non-integer number "
                f"input of {order.run!r}"
            )
    if item.group and item.group.move:
        move = item.group.move
        action = _slot_action("group move", move, actions)
        values = [target.value for target in move.targets]
        _check_values("group move value_input", move.value_input, values, action, move.run)
    if item.group and item.group.choose:
        choose = item.group.choose
        action = _slot_action("group choose", choose, actions)
        _check_values("group choose choice_input", choose.choice_input, [], action, choose.run)
    if item.group and item.group.page_param:
        declared = params.get(item.group.page_param)
        if (
            not isinstance(declared, dict)
            or declared.get("type") not in {"text", "enum"}
            or declared.get("multiple")
        ):
            raise ValueError(
                f"item group page_param {item.group.page_param!r} must be a declared text or "
                "single-choice enum param"
            )
    if item.receive:
        receive = item.receive
        action = _slot_action("receive", receive, actions)
        if receive.value_input and receive.value:
            _check_values(
                "receive value_input", receive.value_input, [receive.value], action, receive.run
            )
    if item.work and item.work.on_finish:
        finish = actions.get(item.work.on_finish)
        if finish is None or finish.workflow is None:
            raise ValueError(
                f"item work on_finish {item.work.on_finish!r} must name a declared workflow action"
            )
    capture = item.capture
    if capture is not None:
        capture_action = actions.get(capture.run)
        if capture_action is None:
            raise ValueError(f"item capture run {capture.run!r} must name a declared action")
        action = capture_action
        if not isinstance(action.inputs.get(capture.text_input), TextActionInput):
            raise ValueError(f"item capture text_input must be a text input of {capture.run!r}")
        if capture.when_input and not isinstance(
            action.inputs.get(capture.when_input), DatetimeInput
        ):
            raise ValueError(f"item capture when_input must be a datetime input of {capture.run!r}")
        if capture.kind_input and not isinstance(
            action.inputs.get(capture.kind_input), (TextActionInput, EnumActionInput)
        ):
            raise ValueError(
                f"item capture kind_input must be a text or enum input of {capture.run!r}"
            )


def _slot_action(
    name: str, slot: ItemSlot, actions: dict[str, ActionDefinition]
) -> ActionDefinition:
    """The declared action a gesture runs, with every input it prefills from the row."""
    action = actions.get(slot.run)
    if action is None:
        raise ValueError(f"item {name} run {slot.run!r} must name a declared action")
    for input_name in slot.inputs:
        if not isinstance(action.inputs.get(input_name), ROW_PREFILL_INPUTS):
            raise ValueError(
                f"item {name} input {input_name!r} must be a declared number, text, "
                f"boolean, enum or image_crop input of {slot.run!r}"
            )
    return action


def _text_inputs(name: str, note: Definition, action: ActionDefinition) -> None:
    """The inputs a note gesture fills itself take text."""
    for field in ("id_input", "text_input"):
        input_name = getattr(note, field, None)
        if input_name and not isinstance(action.inputs.get(input_name), TextActionInput):
            raise ValueError(f"item {name} {field} {input_name!r} must be a text input")


def _check_values(
    name: str, input_name: str, values: list[str], action: ActionDefinition, run: str
) -> None:
    """A gesture's own value goes to a text or single enum input; literal enum options must offer it.

    The reader's client sends the value as one string, so an enum must take one value and its
    literal options must hold that exact string.
    """
    declared = action.inputs.get(input_name)
    if isinstance(declared, EnumActionInput):
        if declared.multiple:
            raise ValueError(f"item {name} {input_name!r} of {run!r} must take a single value")
        if isinstance(declared.options, list):
            options = {option for option in declared.options if isinstance(option, str)}
            missing = [value for value in values if value not in options]
            if missing:
                raise ValueError(
                    f"item {name} {input_name!r} of {run!r} must offer the values {missing!r}"
                )
    elif not isinstance(declared, TextActionInput):
        raise ValueError(f"item {name} {input_name!r} must be a text or enum input of {run!r}")


class ItemFacetValue(Definition):
    """How one value of a facet reads; the declared values lead the choices in this order."""

    value: str = Field(max_length=200)
    label: str = Field(min_length=1, max_length=120)


class ItemFacet(Definition):
    """One choice of the bar: the distinct values of a row column (a list cell counts each entry)."""

    column: str = Field(min_length=1, max_length=128)
    label: str = Field(min_length=1, max_length=60)
    # A column with each value's picture (a declared image column of the list).
    image_column: str | None = Field(default=None, min_length=1, max_length=128)
    values: list[ItemFacetValue] | None = Field(default=None, min_length=1, max_length=50)


SAVED_FILTER_COLUMNS = {"id", "name", "filter", "page"}


class ItemFilterBlock(Definition):
    """Filters and search over the item lists of its page, in the reader's browser.

    A facet shows only while the page's rows hold more than one value for it. Choices are
    remembered per document page on the device; the search text is not. Filtering queries
    nothing: the block narrows the rows the lists already have.

    `quick_column` names the facet whose values with the most rows show as one-tap chips.
    `saved` rows (id, name, filter) are the reader's own quick filters, in front of those;
    `save` and `remove` are the actions that write them, with inputs mapped from a saved
    filter's columns: id, name, filter (the JSON of what narrows) and page (the page's ID).
    """

    type: Literal["item_filter"]
    id: str | None = Field(default=None, max_length=128)
    facets: list[ItemFacet] = Field(default_factory=list, max_length=12)
    search_columns: list[Annotated[str, Field(min_length=1, max_length=128)]] = Field(
        default_factory=list, max_length=20
    )
    placeholder: str | None = Field(default=None, min_length=1, max_length=80)
    # The item lists it narrows, by block id; every item list of the page without it.
    lists: list[Annotated[str, Field(min_length=1, max_length=128)]] | None = Field(
        default=None, min_length=1, max_length=20
    )
    quick_column: Column | None = None
    # Evaluated, the query's rows stand here.
    saved: Query | Annotated[list[dict[str, Any]], Field(max_length=50)] | None = None
    save: ItemSlot | None = None
    remove: ItemSlot | None = None

    @model_validator(mode="after")
    def _filters_something(self) -> ItemFilterBlock:
        if not self.facets and not self.search_columns:
            raise ValueError("item_filter needs facets or search_columns")
        columns = [facet.column for facet in self.facets]
        if len(set(columns)) != len(columns):
            raise ValueError("item_filter facet columns must be unique")
        if self.quick_column and self.quick_column not in columns:
            raise ValueError("item_filter quick_column must be the column of a facet")
        if (self.save or self.remove) and self.saved is None:
            raise ValueError("item_filter save and remove need saved")
        for slot, needed in ((self.save, {"id", "name", "filter"}), (self.remove, {"id"})):
            mapped = set(slot.inputs.values()) if slot else needed
            if not needed <= mapped <= SAVED_FILTER_COLUMNS:
                raise ValueError(
                    f"item_filter save and remove map inputs from {sorted(SAVED_FILTER_COLUMNS)}: "
                    "save needs id, name and filter, remove needs id"
                )
        return self


class ActionHistoryBlock(Definition):
    """The reader's recent action runs on this document, with undo where declared."""

    type: Literal["action_history"]
    id: str | None = Field(default=None, max_length=128)
    title: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=500)
    limit: int = Field(default=10, ge=1, le=50)
    actions: list[Annotated[str, Field(pattern=NAME_PATTERN)]] | None = Field(
        default=None, min_length=1, max_length=128
    )
    # The shared empty state ({title, body, run}), checked by the block validator.
    empty: dict[str, str] | None = None
