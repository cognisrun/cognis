"""Published action definitions and caller-facing run contracts."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Annotated, Any, Literal

from pydantic import Field, TypeAdapter, model_validator
from pydantic.json_schema import SkipJsonSchema

from cognis.models.rich_data import (
    NAME_PATTERN,
    PARAMETER_ADAPTER,
    Binding,
    BooleanParameter,
    DateRangeParameter,
    Definition,
    EnumParameter,
    NumberDefinition,
    Query,
    TextDefinition,
)
from cognis.models.task import WorkOrigin
from cognis.models.workflow import StepDefinition, Workflow

ACTION_FILE_MAX_BYTES = 20 * 1024 * 1024
MAX_OPTION_QUERIES = 32
ACTION_GUEST_FILE_MAX_BYTES = 5 * 1024 * 1024
# The intake input takes what a person would attach to a chat message.
INTAKE_FILE_MAX_BYTES = 200 * 1024 * 1024
INTAKE_TEXT_MAX_LENGTH = 8000
INTAKE_MAX_LINKS = 20
INTAKE_LINK_MAX_LENGTH = 2048
INTAKE_MAX_FILES = 10
INTAKE_MAX_RECORDINGS = 3


class ActionInputPresentation(Definition):
    """Form presentation shared by every action input; never evaluated."""

    label: str | None = Field(default=None, min_length=1, max_length=120)
    description: str | None = Field(default=None, min_length=1, max_length=500)
    # Default presentation flags are omitted so stored payloads keep their shape.
    advanced: bool = Field(default=False, exclude_if=lambda value: value is False)


class EnumActionInput(EnumParameter, ActionInputPresentation):
    pass


class DateRangeActionInput(DateRangeParameter, ActionInputPresentation):
    pass


class BooleanActionInput(BooleanParameter, ActionInputPresentation):
    pass


class NumberActionInput(NumberDefinition, ActionInputPresentation):
    """A number with an optional bound default and star-rating presentation.

    An empty optional number reaches the workflow as null, never as zero.
    """

    default: Annotated[float, Field(allow_inf_nan=False)] | Binding | None = None
    required: bool = Field(default=True, exclude_if=lambda value: value is True)
    placeholder: str | None = Field(default=None, min_length=1, max_length=120)
    display: Literal["stars"] | None = None
    integer: bool = Field(default=False, exclude_if=lambda value: value is False)

    @model_validator(mode="after")
    def check_default(self) -> NumberActionInput:
        if isinstance(self.default, float) and not self.min <= self.default <= self.max:
            raise ValueError("default must be within min and max")
        if self.display == "stars" and (
            self.min != 1
            or not self.max.is_integer()
            or not 1 <= self.max <= 10
            or not isinstance(self.default, float)
            or not self.default.is_integer()
        ):
            raise ValueError(
                "Stars require min=1, an integer max from 1 to 10, and an integer default"
            )
        if self.display == "stars":
            self.integer = True
        if self.integer and (
            not self.min.is_integer()
            or not self.max.is_integer()
            or isinstance(self.default, float)
            and not self.default.is_integer()
        ):
            raise ValueError("integer inputs require whole min, max and default")
        return self


class TextActionInput(TextDefinition, ActionInputPresentation):
    """Text that may be empty unless required; a bound default prefills the form."""

    default: str | Binding = ""
    required: bool = Field(default=False, exclude_if=lambda value: value is False)
    placeholder: str | None = Field(default=None, min_length=1, max_length=120)

    @model_validator(mode="after")
    def check_length(self) -> TextActionInput:
        if isinstance(self.default, str) and len(self.default) > self.max_length:
            raise ValueError("default exceeds max_length")
        return self


class FileInput(ActionInputPresentation):
    """Staged uploads, adopted only at action admission; optional when not required."""

    type: Literal["file"]
    required: bool = Field(default=True, exclude_if=lambda value: value is True)
    accept: list[str] = Field(default_factory=list, max_length=32)
    max_bytes: int = Field(default=ACTION_FILE_MAX_BYTES, ge=1, le=ACTION_FILE_MAX_BYTES)
    max_files: int = Field(default=1, ge=1, le=10)

    @model_validator(mode="after")
    def check_accept(self) -> FileInput:
        _check_accept(self.accept)
        return self


def _check_accept(accept: list[str]) -> None:
    if any(
        re.fullmatch(r"[a-z0-9!#$&^_.+-]+/(?:[a-z0-9!#$&^_.+-]+|\*)", mime) is None
        for mime in accept
    ):
        raise ValueError("accept must contain MIME types or type/* patterns")


class IntakeInput(ActionInputPresentation):
    """A composer: text, links, uploaded files, Library recordings and dictated text.

    The submitted value is ``{text, links, files, recordings, voice_text}``. Files are
    uploads staged for this action like file inputs; recordings are Library recording
    IDs the caller may read. Admission hands the workflow file references and, per
    recording, its transcript artifact or ``transcript_pending``.
    """

    type: Literal["intake"]
    required: bool = Field(default=True, exclude_if=lambda value: value is True)
    placeholder: str | None = Field(default=None, min_length=1, max_length=120)
    accept: list[str] = Field(default_factory=list, max_length=32)
    max_files: int = Field(default=INTAKE_MAX_FILES, ge=0, le=INTAKE_MAX_FILES)
    max_bytes: int = Field(default=INTAKE_FILE_MAX_BYTES, ge=1, le=INTAKE_FILE_MAX_BYTES)

    @model_validator(mode="after")
    def check_accept(self) -> IntakeInput:
        _check_accept(self.accept)
        return self


def gives_person_files(definition: ActionDefinition, inputs: dict[str, Any]) -> bool:
    """Whether raw inputs give files or Library recordings, which only a person may.

    Admission checks uploads and recordings against the person the run acts for; an
    agent acting for them (any agent entry point) must not pass their files on.
    """
    return any(
        name in inputs
        and (
            isinstance(field, FileInput)
            or (
                isinstance(field, IntakeInput)
                and isinstance(inputs[name], dict)
                and bool(inputs[name].get("files") or inputs[name].get("recordings"))
            )
        )
        for name, field in definition.inputs.items()
    )


def action_file_ids(inputs: dict[str, Any]) -> set[str]:
    """Every run-bound upload an admitted action's inputs name.

    File inputs are lists of file references; an intake holds its files and the
    transcripts of its recordings.
    """
    refs: list[Any] = []
    for value in inputs.values():
        if isinstance(value, list):
            refs.extend(value)
        elif isinstance(value, dict):
            refs.extend(value.get("files") or [])
            refs.extend(
                recording.get("transcript")
                for recording in value.get("recordings") or []
                if isinstance(recording, dict)
            )
    return {
        ref["artifact_id"]
        for ref in refs
        if isinstance(ref, dict) and isinstance(ref.get("artifact_id"), str)
    }


class ActionFileRef(Definition):
    """Server-authored reference to an untrusted action upload."""

    artifact_id: str = Field(pattern=r"^art_[0-9a-f]{32}$")
    filename: str
    mime_type: str
    size_bytes: int


class ImageCropInput(ActionInputPresentation):
    """A square crop of a row's photo, submitted as ``[x1, y1, x2, y2]`` in percent.

    A row action maps the input to the row's photo column (an ``art_`` id); the form
    shows that photo and starts from the same row's ``<column>_crop``. Without a
    photo there is nothing to crop, so an optional crop is submitted as null.
    """

    type: Literal["image_crop"]
    required: bool = Field(default=True, exclude_if=lambda value: value is True)


class DatetimeInput(ActionInputPresentation):
    type: Literal["datetime"]
    default: str | None = Field(default=None, max_length=64)

    @model_validator(mode="after")
    def check_default(self) -> DatetimeInput:
        if self.default is not None and self.default != "now":
            action_datetime(self.default)
        return self


def action_datetime(value: Any) -> str:
    """Accept an ISO datetime with an explicit timezone, never a coerced scalar."""
    if not isinstance(value, str) or len(value) > 64:
        raise ValueError("ISO datetime with timezone required")
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise ValueError("datetime requires a timezone")
    return parsed.isoformat()


_ARTIFACT_ID = re.compile(r"art_[0-9a-f]{32}")
_LINK = re.compile(r"https?://[^\s\x00-\x1f\x7f]+", re.IGNORECASE)


def intake_value(value: Any, definition: dict[str, Any]) -> dict[str, Any]:
    """The canonical intake value: ``{text, links, files, recordings, voice_text}``.

    Files are staged upload IDs and recordings Library recording IDs; admission checks
    that the caller may hand over each of them.
    """
    value = {} if value is None else value
    if not isinstance(value, dict) or not set(value) <= {
        "text",
        "links",
        "files",
        "recordings",
        "voice_text",
    }:
        raise ValueError("intake value must be an object")
    text = value.get("text") or ""
    voice_text = value.get("voice_text")
    links = value.get("links") or []
    files = value.get("files") or []
    recordings = value.get("recordings") or []
    if not isinstance(text, str) or len(text) > INTAKE_TEXT_MAX_LENGTH:
        raise ValueError("intake text exceeds bounds")
    if voice_text is not None and (
        not isinstance(voice_text, str) or len(voice_text) > INTAKE_TEXT_MAX_LENGTH
    ):
        raise ValueError("intake voice text exceeds bounds")
    if (
        not isinstance(links, list)
        or len(links) > INTAKE_MAX_LINKS
        or any(
            not isinstance(link, str)
            or len(link) > INTAKE_LINK_MAX_LENGTH
            or _LINK.fullmatch(link) is None
            for link in links
        )
        or len(set(links)) != len(links)
    ):
        raise ValueError("intake links must be distinct http(s) URLs")
    for ids, limit in (
        (files, definition.get("max_files", INTAKE_MAX_FILES)),
        (recordings, INTAKE_MAX_RECORDINGS),
    ):
        if (
            not isinstance(ids, list)
            or len(ids) > limit
            or any(
                not isinstance(item, str) or _ARTIFACT_ID.fullmatch(item) is None for item in ids
            )
            or len(set(ids)) != len(ids)
        ):
            raise ValueError("intake files and recordings must be distinct IDs within limits")
    result = {
        "text": text,
        "links": links,
        "files": files,
        "recordings": recordings,
        "voice_text": voice_text or None,
    }
    if definition.get("required", True) and not input_filled(result):
        raise ValueError("required intake is empty")
    return result


ActionInput = Annotated[
    EnumActionInput
    | DateRangeActionInput
    | NumberActionInput
    | BooleanActionInput
    | TextActionInput
    | DatetimeInput
    | FileInput
    | IntakeInput
    | ImageCropInput,
    Field(discriminator="type"),
]
REQUIRE_ANY_INPUTS = (NumberActionInput, TextActionInput, FileInput, IntakeInput)
UPLOAD_INPUTS = (FileInput, IntakeInput)


def input_label(name: str, definition: ActionInputPresentation) -> str:
    """Return the author label, or the readable input name the form also derives."""
    if definition.label:
        return definition.label
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name)
    spaced = re.sub(r"[_-]+", " ", spaced).lower()
    return spaced[:1].upper() + spaced[1:]


def describe_action(name: str, action: ActionDefinition) -> str:
    """One action for an agent that may run it: its name, label and inputs."""
    inputs = ", ".join(
        f"{key} ({input_label(key, field)}; {field.type}"
        f"{'' if getattr(field, 'required', False) else ', optional'})"
        for key, field in action.inputs.items()
    )
    return f"{name} [{action.label}]: {inputs or 'no inputs'}"


def input_filled(value: Any) -> bool:
    """Whether a canonical number, text, file or intake value counts as provided."""
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, list):
        return bool(value)
    if isinstance(value, dict):
        return any(input_filled(part) for part in value.values())
    return value is not None


def unmet_require_any(action: ActionDefinition, inputs: dict[str, Any]) -> list[str] | None:
    """Return the labels of the first group with no provided input, if any."""
    for group in action.require_any:
        if not any(input_filled(inputs.get(name)) for name in group):
            return [input_label(name, action.inputs[name]) for name in group]
    return None


class InlineActionWorkflow(Definition):
    steps: list[StepDefinition] = Field(min_length=1, max_length=64)

    @model_validator(mode="after")
    def check_workflow(self) -> InlineActionWorkflow:
        Workflow(workflow_id="inline", name="Inline action", steps=self.steps)
        names = [step.name for step in self.steps]
        if len(names) != len(set(names)):
            raise ValueError("workflow step names must be unique")
        return self


OptimisticValue = Annotated[str, Field(max_length=2048)] | int | float | bool | None


class ActionOptimistic(Definition):
    """What an item list shows at once while a run is in flight.

    ``hide`` removes the item's row; ``set`` overlays row columns. Presentation only:
    a failed run restores the row, and the next data load shows server state.
    """

    hide: Literal[True] | None = None
    set: dict[Annotated[str, Field(min_length=1, max_length=128)], OptimisticValue] | None = Field(
        default=None, min_length=1, max_length=24
    )

    @model_validator(mode="after")
    def check_one(self) -> ActionOptimistic:
        if (self.hide is None) == (self.set is None):
            raise ValueError("optimistic needs exactly one of hide: true or set")
        return self


class ActionUndo(Definition):
    """The declared inverse of a workflow action.

    Undo runs ``run`` as a new run of that action with the inputs the completed
    workflow returned in ``outputs.undo``; the server takes them from the result,
    never from the caller. ``item_input`` names this action's input that identifies
    the changed item: undo stays possible until a later run changes the same item
    (without it, until any later run of the document).
    """

    run: str = Field(pattern=NAME_PATTERN)
    inputs_from: Literal["result"] = "result"
    item_input: str | None = Field(default=None, pattern=NAME_PATTERN)


class ActionDefinition(Definition):
    label: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2048)
    confirm: bool = False
    inputs: dict[str, ActionInput] = Field(default_factory=dict, max_length=24)
    require_any: list[list[str]] = Field(default_factory=list, max_length=8)
    workflow: str | InlineActionWorkflow | None = None
    chat: str | None = Field(default=None, min_length=1, max_length=8192)
    limit_per_minute: int | None = Field(default=None, ge=1, le=60)
    # False makes a custom block's request a one-click run for everyone who may act;
    # admission then joins identical requests (RichActions.run). Omitted
    # when true so stored payloads and inline workflow IDs keep their shape.
    confirm_in_view: bool = Field(default=True, exclude_if=lambda value: value is True)
    # Marks an action nobody can run any more: Work board 0.2.34 and 0.2.35 sent comments
    # with it. Read so that the other actions of such a board keep working until it is
    # updated; remove once no board is on those releases.
    person_only: SkipJsonSchema[bool] = Field(
        default=False, exclude_if=lambda value: value is False
    )
    # Only one-click workflows can reuse a completed result.
    idempotent: bool = Field(default=False, exclude_if=lambda value: value is False)
    optimistic: ActionOptimistic | None = None
    undo: ActionUndo | None = None
    # Presentation only: actions sharing a group are alternatives of one choice, and
    # the viewer marks the one a run chose. Omitted when unset so inline workflow IDs
    # keep their shape.
    group: str | None = Field(
        default=None, pattern=NAME_PATTERN, exclude_if=lambda value: value is None
    )

    @model_validator(mode="after")
    def check_target(self) -> ActionDefinition:
        if (self.workflow is None) == (self.chat is None):
            raise ValueError("exactly one workflow or chat target is required")
        if self.chat is not None and (self.optimistic or self.undo):
            raise ValueError("optimistic and undo need a workflow action")
        if self.undo and self.undo.item_input and self.undo.item_input not in self.inputs:
            raise ValueError("undo item_input must name a declared input")
        if isinstance(self.workflow, str) and not 0 < len(self.workflow.strip()) <= 128:
            raise ValueError("workflow ID must be nonempty and bounded")
        if any(re.fullmatch(NAME_PATTERN, name) is None for name in self.inputs):
            raise ValueError("input names must be bounded identifiers")
        for group in self.require_any:
            if not 2 <= len(group) <= 8 or len(set(group)) != len(group):
                raise ValueError("require_any groups need 2 to 8 distinct input names")
            for name in group:
                if not isinstance(self.inputs.get(name), REQUIRE_ANY_INPUTS):
                    raise ValueError(
                        f"require_any input {name!r} must be a declared number, text, file or "
                        "intake input"
                    )
        for name, definition in self.inputs.items():
            if (
                definition.advanced
                and getattr(definition, "required", False)
                and getattr(definition, "default", None) in (None, "")
            ):
                raise ValueError(f"advanced input {name!r} must be optional or have a default")
        for definition in self.inputs.values():
            if (
                isinstance(definition, EnumParameter)
                and isinstance(definition.options, list)
                and (
                    len(definition.options) > 2000
                    or any(
                        isinstance(option, str) and len(option) > 2048
                        for option in definition.options
                    )
                )
            ):
                raise ValueError("enum options exceed bounds")
        return self


# Each action is validated and resolved when the document is written, and a run
# reads only its own definition; the 1 MB payload limit bounds the rest. The cap
# keeps the action names document chat lists in its system prompt small.
MAX_DOCUMENT_ACTIONS = 128

ACTION_ADAPTER: TypeAdapter[dict[str, ActionDefinition]] = TypeAdapter(
    Annotated[dict[str, ActionDefinition], Field(max_length=MAX_DOCUMENT_ACTIONS)]
)


class RowAction(Definition):
    """Pass a table's scalar row key to one ordinary action input."""

    run: str = Field(pattern=NAME_PATTERN)
    input: str = Field(pattern=NAME_PATTERN)


ROW_PREFILL_INPUTS = (
    NumberActionInput,
    TextActionInput,
    BooleanActionInput,
    EnumActionInput,
    ImageCropInput,
)
RowCellValue = Annotated[str, Field(max_length=2048)] | int | float | bool
ROW_COLUMN = Field(min_length=1, max_length=128)


class RowActionWhen(Definition):
    """Show a row action only where one column equals a value or one of a list.

    This is presentation only; the action's workflow must still check that the
    submitted record may be changed.
    """

    column: str = ROW_COLUMN
    equals: RowCellValue | None = None
    in_: list[RowCellValue] | None = Field(default=None, alias="in", min_length=1, max_length=100)

    @model_validator(mode="after")
    def check_condition(self) -> RowActionWhen:
        if ("equals" in self.model_fields_set) == (self.in_ is not None):
            raise ValueError("when needs exactly one of equals or in")
        if "equals" in self.model_fields_set and self.equals is None:
            raise ValueError("when equals must be a string, number or boolean")
        return self


RowActionIcon = Literal["pencil", "trash", "play", "check", "plus", "copy", "archive", "clock"]


class TableRowAction(Definition):
    """An icon button per table row that opens an action prefilled from row columns.

    Mapped values are untrusted defaults the person can edit; action admission
    validates them like any other submitted input.
    """

    run: str = Field(pattern=NAME_PATTERN)
    label: str | None = Field(default=None, min_length=1, max_length=60)
    icon: RowActionIcon | None = None
    inputs: dict[str, Annotated[str, ROW_COLUMN]] = Field(default_factory=dict, max_length=24)
    when: RowActionWhen | None = None


ROW_ACTIONS_ADAPTER: TypeAdapter[list[TableRowAction]] = TypeAdapter(
    Annotated[list[TableRowAction], Field(min_length=1, max_length=8)]
)


class ActionLauncher(Definition):
    """One button of an `actions` block; the form opens in a dialog or sheet."""

    run: str = Field(pattern=NAME_PATTERN)
    label: str | None = Field(default=None, min_length=1, max_length=60)
    icon: RowActionIcon | None = None


ACTION_LAUNCHERS_ADAPTER: TypeAdapter[list[ActionLauncher]] = TypeAdapter(
    Annotated[list[ActionLauncher], Field(min_length=1, max_length=12)]
)


COPY_TEXT_LIMIT = 20_000


def validate_copy_text(value: Any) -> None:
    """The text an `actions` block's Copy button puts on the clipboard."""
    if not isinstance(value, str) or len(value) > COPY_TEXT_LIMIT:
        raise ValueError(f"copy_text must be text of at most {COPY_TEXT_LIMIT} characters")


def _validate_row_actions(
    value: Any, actions: dict[str, ActionDefinition], field: str = "row_actions"
) -> list[dict[str, Any]]:
    row_actions = ROW_ACTIONS_ADAPTER.validate_python(value)
    for row_action in row_actions:
        action = actions.get(row_action.run)
        if action is None:
            raise ValueError(f"{field} run {row_action.run!r} must name a declared action")
        for name in row_action.inputs:
            # Row cells are free-form; only inputs whose values the form can check
            # against the admission contract may be prefilled from them.
            if not isinstance(action.inputs.get(name), ROW_PREFILL_INPUTS):
                raise ValueError(
                    f"{field} input {name!r} must be a declared number, text, boolean, "
                    f"enum or image_crop input of {row_action.run!r}"
                )
    return [
        row_action.model_dump(mode="json", by_alias=True, exclude_none=True)
        for row_action in row_actions
    ]


class ChecklistTarget(Definition):
    """Fixed identity for a checklist workflow."""

    id: str | int | float


def _validate_checklist(block: dict[str, Any], action: ActionDefinition) -> None:
    if not action.workflow or set(action.inputs) not in ({"id"}, {"id", "done"}):
        raise ValueError("checklist run requires a workflow with id and optional boolean done")
    if "done" in action.inputs and not isinstance(action.inputs["done"], BooleanActionInput):
        raise ValueError("checklist done input must be boolean")
    identity = action.inputs["id"]
    items = block.get("items")
    if (
        not isinstance(items, list)
        or not items
        or any(name in block for name in ("checklist", "remediation", "actions"))
    ):
        raise ValueError("checklist run requires items with unique ids")
    seen: set[str | int | float] = set()
    for item in items:
        if not isinstance(item, dict):
            raise ValueError("checklist run requires item objects")
        key = ChecklistTarget.model_validate({"id": item.get("id")}, strict=True).id
        if (isinstance(key, str) and not key.strip()) or key in seen:
            raise ValueError("checklist ids must be nonempty and unique")
        seen.add(key)
        if not (
            (
                isinstance(identity, TextActionInput)
                and isinstance(key, str)
                and len(key) <= identity.max_length
            )
            or (
                isinstance(identity, NumberActionInput)
                and isinstance(key, (float, int))
                and identity.min <= key <= identity.max
            )
            or (
                isinstance(identity, EnumActionInput)
                and not identity.multiple
                and (not isinstance(identity.options, list) or key in identity.options)
            )
        ):
            raise ValueError("checklist item id must match a text, number or single enum input")


def _validate_proposal(block: dict[str, Any], actions: dict[str, ActionDefinition]) -> None:
    """A proposal's Apply sends `{proposal_id, selected: [n]}` and Dismiss `{proposal_id}`."""
    apply = actions.get(str(block.get("apply")))
    if apply is None:
        raise ValueError("proposal apply must name a declared action")
    selected = apply.inputs.get("selected")
    if (
        set(apply.inputs) != {"proposal_id", "selected"}
        or not isinstance(apply.inputs["proposal_id"], TextActionInput)
        or not isinstance(selected, EnumActionInput)
        or not selected.multiple
        # Apply sends row numbers; listed options must be those numbers, not strings.
        or (
            isinstance(selected.options, list)
            and not all(type(option) is int for option in selected.options)
        )
    ):
        raise ValueError(
            "proposal apply action must declare exactly a text input proposal_id and a "
            "multiple enum input selected whose options are row numbers"
        )
    if "dismiss" in block:
        dismiss = actions.get(block["dismiss"])
        if dismiss is None:
            raise ValueError("proposal dismiss must name a declared action")
        if set(dismiss.inputs) != {"proposal_id"} or not isinstance(
            dismiss.inputs["proposal_id"], TextActionInput
        ):
            raise ValueError(
                "proposal dismiss action must declare exactly a text input proposal_id"
            )


def validate_actions_contract(payload: dict[str, Any]) -> None:
    """Validate definitions and references without reading private source data."""
    from cognis.models.deliverable import RichPayloadValidationError

    try:
        actions = ACTION_ADAPTER.validate_python(payload.get("actions", {}))
        if any(re.fullmatch(NAME_PATTERN, name) is None for name in actions):
            raise ValueError("action names must be bounded identifiers")
        # Every evaluation runs every distinct options query of params and inputs.
        option_queries = {
            definition.options.query
            for definition in [
                *(
                    input_definition
                    for action in actions.values()
                    for input_definition in action.inputs.values()
                ),
                *(
                    PARAMETER_ADAPTER.validate_python(parameter)
                    for parameter in (payload.get("params") or {}).values()
                ),
            ]
            if isinstance(definition, EnumParameter) and isinstance(definition.options, Query)
        }
        if len(option_queries) > MAX_OPTION_QUERIES:
            raise ValueError(
                f"at most {MAX_OPTION_QUERIES} distinct enum options queries per document"
            )
        for name, definition in actions.items():
            undo = definition.undo
            if undo is None:
                continue
            inverse = actions.get(undo.run)
            if inverse is None or inverse.workflow is None:
                raise ValueError(f"action {name!r} undo run must name a declared workflow action")
        if actions:
            payload["actions"] = {
                name: definition.model_dump(mode="json", exclude_none=True)
                for name, definition in actions.items()
            }

        def visit(blocks: list[dict[str, Any]]) -> None:
            for block in blocks:
                if "row_action" in block:
                    if block.get("type") not in {"table", "data_table"}:
                        raise ValueError("row_action is only supported on table and data_table")
                    row_action = RowAction.model_validate(block["row_action"])
                    if not (
                        isinstance(block.get("row_key"), str) and 0 < len(block["row_key"]) <= 128
                    ):
                        raise ValueError("row_action requires a bounded row_key column")
                    action = actions.get(row_action.run)
                    input_definition = action.inputs.get(row_action.input) if action else None
                    if not (
                        isinstance(input_definition, (TextActionInput, NumberActionInput))
                        or isinstance(input_definition, EnumParameter)
                        and not input_definition.multiple
                    ):
                        raise ValueError(
                            "row_action must name a declared text, number or single enum input"
                        )
                    block["row_action"] = row_action.model_dump()
                if block.get("type") == "map":
                    for field in ("add_action", "move_action"):
                        if field in block:
                            block[field] = _validate_row_actions(
                                [block[field]], actions, f"map {field}"
                            )[0]
                            mapping = block[field]
                            for name, column in mapping["inputs"].items():
                                # Point ids are strings or integers; only a text input
                                # carries every one of them into the move form.
                                if (
                                    column == "id"
                                    and field == "move_action"
                                    and not isinstance(
                                        actions[mapping["run"]].inputs[name], TextActionInput
                                    )
                                ):
                                    raise ValueError(
                                        f"map {field} input {name!r} of "
                                        f"{mapping['run']!r} must be text for id"
                                    )
                                if column not in {"lat", "lon"}:
                                    continue
                                input_definition = actions[mapping["run"]].inputs[name]
                                if not isinstance(input_definition, NumberActionInput):
                                    raise ValueError(
                                        f"map {field} input {name!r} of "
                                        f"{mapping['run']!r} must be a number for {column}"
                                    )
                                bound = 90 if column == "lat" else 180
                                if (
                                    input_definition.integer
                                    or input_definition.display == "stars"
                                    or input_definition.min > -bound
                                    or input_definition.max < bound
                                ):
                                    raise ValueError(
                                        f"map {field} input {name!r} of {mapping['run']!r} "
                                        f"must be decimal-capable and cover {-bound}..{bound} for {column}"
                                    )
                    if "point_actions" in block:
                        block["point_actions"] = _validate_row_actions(
                            block["point_actions"], actions, "map point_actions"
                        )
                if block.get("type") == "calendar":
                    if "add_action" in block:
                        add = _validate_row_actions(
                            [block["add_action"]], actions, "calendar add_action"
                        )[0]
                        for name in add["inputs"]:
                            # The form receives the clicked day as YYYY-MM-DD text.
                            definition = actions[add["run"]].inputs[name]
                            if (
                                not isinstance(definition, TextActionInput)
                                or definition.max_length < 10
                            ):
                                raise ValueError(
                                    f"calendar add_action input {name!r} of {add['run']!r} "
                                    "must be text with max_length of at least 10 for date"
                                )
                        block["add_action"] = add
                    if "event_actions" in block:
                        block["event_actions"] = _validate_row_actions(
                            block["event_actions"], actions, "calendar event_actions"
                        )
                if block.get("type") == "person_profile":
                    # Profile buttons prefill from the person row or a section row.
                    if "actions" in block:
                        block["actions"] = _validate_row_actions(
                            block["actions"], actions, "person_profile actions"
                        )
                    for group in ("section_actions", "row_actions"):
                        if isinstance(block.get(group), dict):
                            block[group] = {
                                section: _validate_row_actions(
                                    items, actions, f"person_profile {group}.{section}"
                                )
                                for section, items in block[group].items()
                            }
                    continue
                if "row_actions" in block:
                    if block.get("type") not in {"table", "data_table"}:
                        raise ValueError("row_actions is only supported on table and data_table")
                    if not (
                        isinstance(block.get("row_key"), str) and 0 < len(block["row_key"]) <= 128
                    ):
                        raise ValueError("row_actions requires a bounded row_key column")
                    block["row_actions"] = _validate_row_actions(block["row_actions"], actions)
                if block.get("type") == "data_table" and isinstance(block.get("item"), dict):
                    from cognis.models.rich_items import ITEM_ADAPTER, validate_item_actions

                    validate_item_actions(
                        ITEM_ADAPTER.validate_python(block["item"]),
                        actions,
                        payload.get("params") or {},
                        {page.get("id") for page in payload.get("pages") or []},
                    )
                if block.get("type") == "item_filter":
                    from cognis.models.rich_items import validate_item_filter_actions

                    validate_item_filter_actions(block, actions)
                if block.get("type") == "proposal":
                    _validate_proposal(block, actions)
                if block.get("type") == "action_history":
                    for name in block.get("actions") or []:
                        if name not in actions:
                            raise ValueError(f"action_history action {name!r} must be declared")
                empty = block.get("empty")
                if (
                    isinstance(empty, dict)
                    and "run" in empty
                    and not (isinstance(empty["run"], str) and empty["run"] in actions)
                ):
                    raise ValueError("empty run must name a declared action")
                if "run" in block and (
                    not (
                        block.get("type") in ("action", "checklist", "incident_checklist")
                        or (block.get("type") == "callout" and block.get("variant") == "focus")
                    )
                    or not isinstance(block["run"], str)
                    or block["run"] not in actions
                ):
                    raise ValueError(
                        "action block, checklist and focus callout run must name a declared action"
                    )
                if "run" in block and block.get("type") in ("checklist", "incident_checklist"):
                    _validate_checklist(block, actions[block["run"]])
                if block.get("type") == "custom":
                    for name in block.get("actions", []):
                        action = actions.get(name)
                        if action is None:
                            raise ValueError(f"custom block action {name!r} must be declared")
                        # The frame cannot pick files; uploads stay in the action form.
                        if any(isinstance(item, FileInput) for item in action.inputs.values()):
                            raise ValueError(
                                f"custom block action {name!r} must not declare file inputs"
                            )
                    continue
                if block.get("type") == "actions":
                    copy_text = block.get("copy_text")
                    if copy_text is not None and not isinstance(copy_text, dict):
                        validate_copy_text(copy_text)
                    if copy_text is not None and block.get("items") is None:
                        continue  # A panel with only its Copy button.
                    launchers = ACTION_LAUNCHERS_ADAPTER.validate_python(block.get("items"))
                    for launcher in launchers:
                        if launcher.run not in actions:
                            raise ValueError(
                                f"actions item run {launcher.run!r} must name a declared action"
                            )
                    block["items"] = [
                        launcher.model_dump(mode="json", exclude_none=True)
                        for launcher in launchers
                    ]
                    continue
                for key in ("blocks", "children", "items"):
                    if isinstance(block.get(key), list):
                        visit([item for item in block[key] if isinstance(item, dict)])

        from cognis.rendering.rich_pages import rich_block_roots

        for blocks, _path in rich_block_roots(payload):
            visit(blocks)
    except ValueError as exc:
        raise RichPayloadValidationError(
            reason="invalid_rich_action_definition", path="$.actions", expected=str(exc)
        ) from exc


class ActionRunRequest(Definition):
    inputs: dict[str, Any] = Field(default_factory=dict, max_length=24)
    params: dict[str, Any] = Field(default_factory=dict, max_length=24)
    idempotency_key: str = Field(min_length=1, max_length=128)
    # What the reader acted on (an item's title), shown in their action history.
    item_label: str | None = Field(default=None, min_length=1, max_length=200)
    # Run the declared inverse of this earlier run of the caller; the server takes
    # the inputs from that run's result and ignores the submitted ones.
    undo_of: str | None = Field(default=None, min_length=1, max_length=128)
    # Try the caller's own failed run of this action again. Without ``inputs`` the server uses
    # what that run recorded, on the current document, and repeats of the request answer with
    # the one run it starts; with ``inputs`` the person changed something. Either way files the
    # failed run holds count as uploaded.
    retry_of: str | None = Field(default=None, min_length=1, max_length=128)
    # The person agreed to repeat steps of that run that may already have taken effect.
    confirm_repeat: bool = False


class ActionRunUndo(Definition):
    """Whether the declared inverse of a completed run can still run."""

    run: str
    available: bool
    # Why not: "undone" already reverted, "changed" a later run changed the item,
    # "no_result" the workflow returned nothing to undo, "other" someone else's run,
    # "revised" a later revision changed the action's undo or its inverse.
    reason: Literal["undone", "changed", "no_result", "other", "revised"] | None = None


class ActionRunResponse(Definition):
    run_id: str
    lineage_id: str
    deliverable_id: str
    action: str
    triggered_by: str
    surface: Literal["owner", "grant", "project", "link"]
    share_id: str | None = None
    guest_label: str | None = None
    status: str
    outcome_summary: str | None = None
    error: str | None = None
    # "document" marks a refusal: ``error`` is the document's own error() text, shown as
    # written at the button. "revision" marks a conflict with a newer revision of the document
    # (the person refreshes). A failed run without either is a failure; ``error`` is then a
    # reason only when one is worth showing (never a task or run detail).
    error_source: Literal["document", "revision"] | None = None
    task_id: str | None = None
    submission_id: str | None = None
    conversation_id: str | None = None
    created_at: datetime
    completed_at: datetime | None = None
    inputs: dict[str, Any] = Field(default_factory=dict)
    params: dict[str, Any] = Field(default_factory=dict)
    steps: list[ActionStepResponse] = Field(default_factory=list)
    owner_attention: str | None = None
    # Set only on a run request answered by an earlier run of a one-click action
    # (confirm_in_view false): "in_flight" joined a queued or running identical
    # run, "debounced" an identical run admitted moments ago, "unchanged" the
    # last completed identical run of an opted-in workflow with nothing changed.
    joined: Literal["in_flight", "debounced", "unchanged"] | None = None
    item_label: str | None = None
    undo_of: str | None = None
    # Present on a completed run of an action that declares undo.
    undo: ActionRunUndo | None = None
    # On an unsuccessful run: whether this caller may try it again with the recorded inputs,
    # and the run that already did.
    can_retry: bool = False
    retried_by: str | None = None


AgentFixState = Literal["none", "working", "replied", "waiting", "awaiting_owner", "failed"]


class ActionFix(Definition):
    """Where the person's request to the agent about a failed run stands.

    ``state``: ``none`` (not asked yet), ``working`` (the agent is on it), ``replied``
    (it answered or finished), ``waiting`` (it asked the person something), ``failed``
    (the request did not reach it), ``awaiting_owner`` (another person commented; only the
    document owner sends it to the agent).
    """

    state: AgentFixState
    #: Whether this person sends to the agent (the owner) or only comments.
    can_send: bool
    #: The document's agent, by the name people see.
    agent_name: str | None = None
    #: The conversation the request went to, or would go to; the mini chat opens it.
    conversation_id: str | None = None
    turn_id: str | None = None
    #: The comment thread at the action's block.
    thread_id: str | None = None


class AgentFixRequest(Definition):
    """The prefilled comment the person sends with one tap."""

    body: str = Field(min_length=1, max_length=2000)


class ActionStepResponse(Definition):
    name: str
    type: str
    status: str


class ActionRunsResponse(Definition):
    items: list[ActionRunResponse]
    agent_name: str | None = None
    can_act: bool
    can_inspect: bool = False
    # Cursor of the next older page when more runs exist.
    next_cursor: str | None = None
    # Owner only: the origin action runs of this document file their work under
    # (docs/specs/work-items.md); the work-items list reads it with the run anchors.
    work_origin: WorkOrigin | None = None
