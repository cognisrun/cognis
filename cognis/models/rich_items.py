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
from cognis.models.rich_data import NAME_PATTERN, Definition
from cognis.rendering.chart_colors import CHART_HUE_TOKENS
from cognis.rendering.rich_visuals import RICH_ICON_SYMBOLS

Column = Annotated[str, Field(min_length=1, max_length=128)]

ITEM_SLOTS = ("done", "snooze", "edit", "decide", "delegate", "ask", "open", "drop")
SnoozePreset = Literal["hour", "evening", "morning", "next_week", "pick"]
SNOOZE_PRESETS: tuple[SnoozePreset, ...] = ("hour", "evening", "morning", "next_week", "pick")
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


class ItemDetail(Definition):
    """The detail sheet: extra fields, an editable note and the item's history."""

    columns: list[Column] = Field(default_factory=list, max_length=12)
    notes_column: Column | None = None
    # A row field holding a list of {at, actor?, text} entries (or that list as JSON text).
    history_column: Column | None = None


class ItemCapture(Definition):
    """Quick capture above the list: free text parsed for a date and time."""

    run: str = Field(pattern=NAME_PATTERN)
    text_input: str = Field(pattern=NAME_PATTERN)
    when_input: str | None = Field(default=None, pattern=NAME_PATTERN)
    kind_input: str | None = Field(default=None, pattern=NAME_PATTERN)
    placeholder: str | None = Field(default=None, min_length=1, max_length=80)


class ItemDeclaration(Definition):
    """How the rows of an item list read and which action each gesture runs."""

    title_column: Column
    kind_column: Column | None = None
    # Labels, icons and hues of the kind column's values; other values show as written.
    kinds: dict[Annotated[str, Field(min_length=1, max_length=64)], ItemKind] = Field(
        default_factory=dict, max_length=24
    )
    due_column: Column | None = None
    source: ItemSource | None = None
    # Work item IDs attached to the row; rendered by the live work card (later phase).
    work_column: Column | None = None
    detail: ItemDetail | None = None
    capture: ItemCapture | None = None
    # Show the first N rows; the reader expands the rest in place.
    limit: int | None = Field(default=None, ge=1, le=100)
    done: ItemSlot | None = None
    snooze: SnoozeSlot | None = None
    edit: ItemSlot | None = None
    decide: DecideSlot | None = None
    delegate: ItemSlot | None = None
    ask: ItemSlot | None = None
    open: ItemSlot | None = None
    drop: ItemSlot | None = None

    def slots(self) -> dict[str, ItemSlot]:
        """The declared gesture slots by name."""
        return {name: slot for name in ITEM_SLOTS if (slot := getattr(self, name)) is not None}

    def columns(self) -> set[str]:
        """Every row column the item list reads."""
        names = {self.title_column, self.kind_column, self.due_column, self.work_column}
        if self.source:
            names |= {self.source.label_column, self.source.url_column, self.source.kind_column}
        if self.detail:
            names |= {*self.detail.columns, self.detail.notes_column, self.detail.history_column}
        for slot in self.slots().values():
            names |= set(slot.inputs.values())
            if slot.when:
                names.add(slot.when.column)
            if isinstance(slot, DecideSlot):
                names.add(slot.options_column)
        return {name for name in names if name}


ITEM_ADAPTER: TypeAdapter[ItemDeclaration] = TypeAdapter(ItemDeclaration)


def validate_item_actions(
    item: ItemDeclaration, actions: dict[str, ActionDefinition], params: dict[str, Any]
) -> None:
    """Check every slot against the declared actions and document params."""
    for name, slot in item.slots().items():
        action = actions.get(slot.run)
        if action is None:
            raise ValueError(f"item {name} run {slot.run!r} must name a declared action")
        for input_name in slot.inputs:
            if not isinstance(action.inputs.get(input_name), ROW_PREFILL_INPUTS):
                raise ValueError(
                    f"item {name} input {input_name!r} must be a declared number, text, "
                    f"boolean, enum or image_crop input of {slot.run!r}"
                )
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
    capture = item.capture
    if capture is not None:
        action = actions.get(capture.run)
        if action is None:
            raise ValueError(f"item capture run {capture.run!r} must name a declared action")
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
