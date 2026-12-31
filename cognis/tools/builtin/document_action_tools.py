"""Agent tools that run a Rich deliverable's declared actions as the acting person."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from typing import TYPE_CHECKING, Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from cognis import json_codec as json
from cognis.core.artifact_access import artifact_authorized_for_conversation
from cognis.core.feedback.primitives import Actor, FeedbackError, digest, encode
from cognis.models.deliverable import DeliverableRevisionError
from cognis.models.rich_actions import (
    ACTION_ADAPTER,
    ActionRunRequest,
    ActionRunResponse,
    FileInput,
    IntakeInput,
)
from cognis.models.tool import NativeToolDefinition as ToolDefinition
from cognis.models.tool import ToolResult, ToolSource
from cognis.store.content_liveness import DELIVERABLE_MIRROR_PURPOSE
from cognis.store.deliverable_storage import hydrate_deliverable_payload
from cognis.store.models import ArtifactRecordRow, DeliverableActionRun, DeliverableRow

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from cognis.core.rich_actions import RichActions

_SOURCE = ToolSource(type="builtin")

DELIVERABLE_ACTION_RUN_TOOL = ToolDefinition(
    name="deliverable_action_run",
    description=(
        "Run a declared action of a published Rich deliverable (dlv_) exactly as its "
        "Run button does: same input validation, owner workflow and run audit. The latest "
        "revision of the document runs. Needs write access to the document. Returns the "
        "run_id and status; follow it with deliverable_action_get. A repeated call with "
        "the same idempotency_key returns the same run instead of starting another."
    ),
    parameters={
        "type": "object",
        "properties": {
            "deliverable_id": {
                "type": "string",
                "minLength": 1,
                "maxLength": 64,
                "description": "dlv_ ID of any revision of the document.",
            },
            "action": {"type": "string", "minLength": 1, "maxLength": 64},
            "inputs": {
                "type": "object",
                "description": "Values for the action's declared inputs. A file input takes "
                "a list of IDs of the person's saved files that you can read (art_...), only "
                "on the person's own documents; each is copied for this run, the copy is "
                "visible to everyone who sees the document, and the source stays. Files and "
                "recordings of an intake input are not supported.",
            },
            "params": {
                "type": "object",
                "description": "Document params the action's bindings evaluate with, as "
                "a reader's current view would set them. Omitted params use their defaults.",
            },
            "idempotency_key": {"type": "string", "minLength": 1, "maxLength": 128},
        },
        "required": ["deliverable_id", "action"],
        "additionalProperties": False,
    },
    source=_SOURCE,
    category="artifact",
    read_only=False,
    non_bypassable=True,
    mutation_kind="execute",
    side_effects=[
        "Starts the action's workflow under the document owner's agent, with every effect "
        "that workflow has, and records the run in the document's action history."
    ],
    timeout_seconds=60,
    max_result_size=20_000,
)

DELIVERABLE_ACTION_GET_TOOL = ToolDefinition(
    name="deliverable_action_get",
    description=(
        "Read the current status, steps and outcome summary of a run started with "
        "deliverable_action_run (or by the same person in the document)."
    ),
    parameters={
        "type": "object",
        "properties": {
            "deliverable_id": {"type": "string", "minLength": 1, "maxLength": 64},
            "run_id": {"type": "string", "minLength": 1, "maxLength": 64},
        },
        "required": ["deliverable_id", "run_id"],
        "additionalProperties": False,
    },
    source=_SOURCE,
    category="artifact",
    read_only=True,
    timeout_seconds=30,
    max_result_size=20_000,
)

DOCUMENT_ACTION_TOOLS = (DELIVERABLE_ACTION_RUN_TOOL, DELIVERABLE_ACTION_GET_TOOL)


class _RunArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    deliverable_id: str
    action: str = Field(min_length=1, max_length=64)
    inputs: dict[str, Any] = Field(default_factory=dict)
    params: dict[str, Any] = Field(default_factory=dict)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)


class _GetArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    deliverable_id: str
    run_id: str = Field(min_length=1, max_length=64)


def _note_actions(payload: Any) -> set[str]:
    """The actions that write a person's private notes on an item (``item.detail.notes``)."""
    found: set[str] = set()
    if isinstance(payload, dict):
        item = payload.get("item")
        detail = item.get("detail") if isinstance(item, dict) else None
        notes = detail.get("notes") if isinstance(detail, dict) else None
        for name in ("add", "edit", "delete"):
            change = notes.get(name) if isinstance(notes, dict) else None
            if isinstance(change, dict) and isinstance(change.get("run"), str):
                found.add(change["run"])
        payload = list(payload.values())
    if isinstance(payload, list):
        for value in payload:
            found |= _note_actions(value)
    return found


def _agent_may_run(action: str, inputs: dict[str, Any]) -> Callable[[DeliverableRow], bool]:
    """Refuse what only a person may submit.

    File inputs take saved files the agent can read (``_stage_saved_files``). An intake
    takes text and links from an agent, never files or Library recordings: the admission
    checks those against the person, not the agent's narrower document scope.
    """

    def admits(head: DeliverableRow) -> bool:
        if action in _note_actions(head.rich_payload or {}):
            # The run would carry the person's name, and these are the person's own words.
            raise FeedbackError(
                403,
                "notes_by_person",
                "Private notes are written only by the person, in the document",
            )
        definitions = ACTION_ADAPTER.validate_python((head.rich_payload or {}).get("actions", {}))
        definition = definitions.get(action)
        if definition is None:
            return True
        for name, field in definition.inputs.items():
            value = inputs.get(name)
            if (
                isinstance(field, IntakeInput)
                and isinstance(value, dict)
                and (value.get("files") or value.get("recordings"))
            ):
                raise FeedbackError(
                    422,
                    "file_inputs_unsupported",
                    "Files and recordings of an intake input cannot be given through this tool",
                )
        return True

    return admits


async def _may_give(
    db: AsyncSession, row: ArtifactRecordRow, email: str, runtime_metadata: dict[str, Any]
) -> bool:
    """Whether the saved file is the person's own and the agent may read it."""
    return (
        row.owner_email == email
        and row.purpose != DELIVERABLE_MIRROR_PURPOSE
        and await artifact_authorized_for_conversation(
            db,
            artifact=row,
            owner_email=email,
            conversation_id=runtime_metadata.get("conversation_id"),
            agent_id=runtime_metadata.get("agent_id"),
            session_id=runtime_metadata.get("session_id"),
        )
    )


async def _stage_saved_files(
    actions: RichActions,
    actor: Actor,
    subject_id: str,
    head: DeliverableRow,
    action: str,
    request: ActionRunRequest,
    runtime_metadata: dict[str, Any],
) -> tuple[ActionRunRequest, list[str]]:
    """Replace saved file IDs in file inputs with uploads of this run.

    Each source is the person's own file and the agent must be able to read it: a copy
    is visible to everyone who sees the document, so neither a file somebody else shared
    with the person nor somebody else's document takes part. The upload is then admitted
    exactly as a person's: same type, size and image checks, bound to this run.

    Also returns the source IDs, which admission authorizes again.
    """
    definition = ACTION_ADAPTER.validate_python((head.rich_payload or {}).get("actions", {})).get(
        action
    )
    given = {
        name: (field, request.inputs[name])
        for name, field in (definition.inputs.items() if definition else ())
        if isinstance(field, FileInput) and request.inputs.get(name)
    }
    if not given:
        return request, []
    from cognis.core.content_refs import current_revision_ref
    from cognis.core.rich_actions import file_size_limit

    email = actor.user_email
    assert email is not None
    if head.owner_email != email:
        raise FeedbackError(
            403,
            "file_inputs_unsupported",
            "Saved files can be given only to the person's own documents",
        )
    sources: dict[str, list[ArtifactRecordRow]] = {}
    async with actions.factory() as db:
        for name, (field, value) in given.items():
            if (
                not isinstance(value, list)
                or len(value) > field.max_files
                or not all(isinstance(item, str) for item in value)
            ):
                raise FeedbackError(
                    422,
                    "invalid_inputs",
                    f"{name} takes a list of up to {field.max_files} file IDs",
                )
            sources[name] = []
            for item in value:
                row = await db.get(ArtifactRecordRow, await current_revision_ref(db, item))
                if row is None or not await _may_give(db, row, email, runtime_metadata):
                    raise FeedbackError(404, "file_not_found", f"File not found: {item}")
                if row.size_bytes > file_size_limit(actor, field):
                    raise FeedbackError(413, "file_too_large", f"File is too large: {item}")
                # Only the revision named is copied, so a repeated call never stages other
                # content than an earlier one under the same key.
                if row.artifact_id != item:
                    raise FeedbackError(
                        409,
                        "file_revised",
                        f"{item} has a newer revision; pass {row.artifact_id}",
                    )
                sources[name].append(row)
    # A reused idempotency key with other files must not find the files staged before.
    key = digest(
        encode([request.idempotency_key, {name: value for name, (_, value) in given.items()}])
    )[:64]
    inputs = dict(request.inputs)
    for name, rows in sources.items():
        staged = []
        for slot, row in enumerate(rows):
            try:
                content, _ = await actions.store.async_load(
                    row.namespace, row.object_id, row.filename
                )
            except FileNotFoundError as exc:
                raise FeedbackError(
                    404, "file_not_found", f"File not found: {row.artifact_id}"
                ) from exc
            ref = await actions.upload(
                actor,
                subject_id,
                head.deliverable_id,
                action,
                name,
                key,
                row.filename,
                row.mime_type,
                len(content),
                _single_chunk(content),
                slot,
            )
            staged.append(ref.artifact_id)
        inputs[name] = staged
    staged_request = request.model_copy(update={"inputs": inputs, "idempotency_key": key})
    return staged_request, [row.artifact_id for rows in sources.values() for row in rows]


async def _single_chunk(content: bytes) -> AsyncIterator[bytes]:
    yield content


async def authorize_document_head(
    db: AsyncSession, head_id: str, *, user_email: str, runtime_metadata: dict[str, Any]
) -> None:
    """Require the agent's revision access and the person's read access to a lineage head.

    The agent needs the write access a revision needs; the person must be able to read
    the head from the calling conversation.
    """
    from cognis.core.content_refs import authorize_supersedes_target
    from cognis.core.deliverable_reads import readable_deliverables

    conversation_id = runtime_metadata.get("conversation_id")
    try:
        await authorize_supersedes_target(
            db,
            head_id,
            user_email=user_email,
            accessor_conversation_id=conversation_id,
            accessor_agent_id=runtime_metadata.get("agent_id"),
            accessor_session_id=runtime_metadata.get("session_id"),
        )
    except DeliverableRevisionError as exc:
        if exc.code == "supersedes_access_denied":
            raise FeedbackError(403, "access_denied", str(exc)) from exc
        raise FeedbackError(404, "not_found", "Deliverable not found") from exc
    readable = await readable_deliverables(
        db, [head_id], user_email, accessor_conversation_id=conversation_id
    )
    if head_id not in readable:
        raise FeedbackError(404, "not_found", "Deliverable not found")


async def authorized_head(
    db: AsyncSession, deliverable_id: str, *, user_email: str, runtime_metadata: dict[str, Any]
) -> DeliverableRow:
    """Resolve any revision ID to its lineage head and authorize it."""
    from cognis.store.queries import get_deliverable, get_deliverable_lineage_head

    start = await get_deliverable(db, deliverable_id)
    head = (
        await get_deliverable_lineage_head(db, start.lineage_id or start.deliverable_id)
        if start is not None
        else None
    )
    if head is None:
        raise FeedbackError(404, "not_found", "Deliverable not found")
    await authorize_document_head(
        db, head.deliverable_id, user_email=user_email, runtime_metadata=runtime_metadata
    )
    return head


def _error(code: str, message: str, **details: Any) -> ToolResult:
    payload = {"error": code, "message": message, **details}
    return ToolResult(output=json.dumps(payload), is_error=True, metadata=payload)


def _run_result(run: ActionRunResponse) -> ToolResult:
    payload = run.model_dump(
        mode="json",
        include={
            "run_id",
            "deliverable_id",
            "action",
            "status",
            "outcome_summary",
            "error",
            "error_source",
            "owner_attention",
            "steps",
            "inputs",
            "params",
            "created_at",
            "completed_at",
            "conversation_id",
        },
    )
    return ToolResult(output=json.dumps(payload, ensure_ascii=False), metadata=payload)


async def handle_document_action_tool(
    tool_name: str,
    arguments: dict[str, Any],
    *,
    actions: RichActions | None,
    session_factory: Any | None,
    user_email: str | None,
    runtime_metadata: dict[str, Any],
    source_tool_call_id: str | None,
) -> ToolResult:
    """Authorize the agent on the lineage head, then act through RichActions as the person.

    `authorize_document_head` holds again inside the run's admission transaction. The
    person's act permission and the action's admission stay with RichActions.
    """
    if actions is None or session_factory is None or not user_email:
        return _error("unavailable", "Document actions are not available here.")
    conversation_id = runtime_metadata.get("conversation_id")
    try:
        parsed: _RunArguments | _GetArguments = (
            _RunArguments.model_validate(arguments)
            if tool_name == DELIVERABLE_ACTION_RUN_TOOL.name
            else _GetArguments.model_validate(arguments)
        )
        request = (
            ActionRunRequest(
                inputs=parsed.inputs,
                params=parsed.params,
                idempotency_key=parsed.idempotency_key
                or digest(
                    encode([conversation_id, runtime_metadata.get("turn_id"), source_tool_call_id])
                )[:64],
            )
            if isinstance(parsed, _RunArguments)
            else None
        )
    except ValidationError as exc:
        return _error("invalid_arguments", str(exc.errors(include_url=False)[0]["msg"]))
    email = user_email

    sources: list[str] = []

    async def authorize(db: AsyncSession, head_id: str) -> None:
        await authorize_document_head(
            db, head_id, user_email=email, runtime_metadata=runtime_metadata
        )
        # Access to a source may have been revoked while it was copied.
        for artifact_id in sources:
            row = await db.get(ArtifactRecordRow, artifact_id)
            if row is None or not await _may_give(db, row, email, runtime_metadata):
                raise FeedbackError(404, "file_not_found", f"File not found: {artifact_id}")

    try:
        async with session_factory() as db:
            head = await authorized_head(
                db, parsed.deliverable_id, user_email=email, runtime_metadata=runtime_metadata
            )
            if isinstance(parsed, _GetArguments):
                # Only a run of this document is followed; resolving the document's
                # feedback subject for anything else would write one.
                existing = await db.get(DeliverableActionRun, parsed.run_id)
                if existing is None or existing.lineage_id != (
                    head.lineage_id or head.deliverable_id
                ):
                    raise FeedbackError(404, "not_found", "Action run not found")
        if isinstance(parsed, _RunArguments):
            # Refuse before the document's feedback subject is resolved (and written).
            await hydrate_deliverable_payload(head, actions.store)
            _agent_may_run(parsed.action, parsed.inputs)(head)
        actor = Actor.user(user_email)
        subject_id = await actions.subject(actor, head.deliverable_id)
        if request is None:
            assert isinstance(parsed, _GetArguments)
            return _run_result(await actions.get(actor, subject_id, parsed.run_id))
        assert isinstance(parsed, _RunArguments)
        request, sources = await _stage_saved_files(
            actions, actor, subject_id, head, parsed.action, request, runtime_metadata
        )
        run = await actions.run(
            actor,
            subject_id,
            head.deliverable_id,
            parsed.action,
            request,
            admits=_agent_may_run(parsed.action, request.inputs),
            authorize=authorize,
        )
    except FeedbackError as exc:
        return _error(exc.code, str(exc), **exc.details)
    return _run_result(run)
