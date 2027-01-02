"""Deliverable action admission, owner execution and retained run audit."""

from __future__ import annotations

import asyncio
import io
import logging
import re
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, cast

from sqlalchemy import Table, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.artifacts.preview import classify_artifact_preview, supports_artifact_view
from cognis.artifacts.store import ArtifactStore
from cognis.core.action_outcomes import refusal_from_step_runs
from cognis.core.cluster_signals import (
    ClusterSignalKind,
    ClusterSignalScope,
    ClusterSignalService,
)
from cognis.core.content_access import note_content_access
from cognis.core.evaluation_runtime import EvaluationError
from cognis.core.events import Event, EventBus, EventType
from cognis.core.feedback.primitives import Actor, FeedbackError, digest, encode
from cognis.core.feedback.service import FeedbackService
from cognis.core.image_variants import heif_to_jpeg, is_heif
from cognis.core.packages.ownership import app_owner
from cognis.core.project_access import resolve_project_role_by_id
from cognis.core.recordings.service import readable_recording
from cognis.core.recordings.transcripts import agent_text
from cognis.core.rich_data import RichDataService
from cognis.core.staged_attachments import stage_attachment
from cognis.core.task_queue import TaskQueue
from cognis.core.workflow_registry import WorkflowRegistry
from cognis.models import feedback as feedback_dto
from cognis.models.rich_actions import (
    ACTION_ADAPTER,
    ACTION_FILE_MAX_BYTES,
    ACTION_GUEST_FILE_MAX_BYTES,
    ActionDefinition,
    ActionFileRef,
    ActionRunRequest,
    ActionRunResponse,
    ActionRunsResponse,
    ActionRunUndo,
    ActionStepResponse,
    ActionUndo,
    FileInput,
    InlineActionWorkflow,
    IntakeInput,
    action_file_ids,
    unmet_require_any,
)
from cognis.models.rich_data import SourceRevision
from cognis.models.task import TaskDelivery, WorkOrigin
from cognis.models.workflow import (
    ActionSurface,
    CompletionDeliveryPolicy,
    CompletionModeFamily,
    DeliverableActionContext,
    Workflow,
    WorkflowState,
    canonical_workflow_digest,
    pin_effective_workflow,
)
from cognis.rendering.render_worker import RenderWorkerError
from cognis.store.content_liveness import artifact_row_is_live, deliverable_row_is_readable
from cognis.store.deliverable_storage import hydrate_deliverable_payload
from cognis.store.feedback_models import FeedbackSubmissionRow
from cognis.store.models import (
    Agent,
    ArtifactRecordRow,
    Conversation,
    DeliverableActionRun,
    DeliverableRow,
    Session,
    StepRun,
    Task,
    WorkflowRow,
)
from cognis.store.queries import (
    get_deliverable,
    get_deliverable_lineage_head,
    insert_row_if_absent,
)

logger = logging.getLogger(__name__)

# A one-click request identical to a run admitted this recently joins that run.
ONE_CLICK_DEBOUNCE = timedelta(seconds=5)
_TERMINAL_RUN = frozenset({"completed", "failed", "cancelled"})
# A revision's actions and data sources, as far as undo depends on them.
type _Revision = tuple[dict[str, ActionDefinition], Any]
_UNDO_REFUSALS = {
    "undone": "This action was already undone.",
    "changed": "The item changed after this action, so it can no longer be undone.",
    "no_result": "This action left nothing to undo.",
    "other": "Only the person who ran this action can undo it.",
    "revised": (
        "The app changed how this action is undone or which data it uses, "
        "so it can no longer be undone."
    ),
}
_NOT_A_FAILURE = "This did not fail, so there is nothing to try again."
_FILE_TAKEN = "A newer attempt already uses the files sent with this."
HISTORY_PAGE_MAX = 50
# Encoded run request bounds: an intake carries up to two texts and its links.
ACTION_REQUEST_MAX_BYTES = 32_000
INTAKE_REQUEST_MAX_BYTES = 160_000


def _check_key_binding(run: DeliverableActionRun, request: ActionRunRequest) -> None:
    """Refuse to answer a request with a run its key made for another purpose.

    A retried undo returns its run; a key reused across an undo and a direct run
    must not pass one off as the other, whichever of them created the run.
    """
    if run.undo_of != request.undo_of:
        raise FeedbackError(409, "idempotency_conflict", "This request key was already used.")


def _retry_key(run_id: str) -> str:
    """The key of the one run that tries a failed run again unchanged.

    Derived, so repeated requests meet in one run and a failed run finds its retry.
    """
    return f"retry:{run_id}"


def _retry_id(run: DeliverableActionRun) -> str:
    return _run_id(run.lineage_id, run.action, run.triggered_by, _retry_key(run.run_id))


def _may_have_acted(step: StepRun) -> bool:
    """Whether running a step again could repeat something it already did.

    Unlike a task retry, trying an action again runs its workflow from the start, so a step
    that completed counts too. Safe are reads, calls that never left and writes the document
    itself turned down (its own check, or a newer revision).
    """
    info = step.runtime_info if isinstance(step.runtime_info, dict) else {}
    if step.step_type == "run":
        return True
    return (
        info.get("allow_side_effects") is True
        and info.get("dispatch_started") is not False
        and not (info.get("tool_read_only") is True and not info.get("program_execution"))
        and not (
            step.status == "failed"
            and (info.get("revision_conflict_head") or info.get("sql_user_error"))
        )
    )


def _entered(inputs: dict[str, Any]) -> dict[str, Any]:
    """A run's recorded inputs as a person submits them: files and recordings by ID."""
    entered: dict[str, Any] = {}
    for name, value in inputs.items():
        if isinstance(value, list):
            entered[name] = [
                item["artifact_id"] if isinstance(item, dict) and "artifact_id" in item else item
                for item in value
            ]
        elif isinstance(value, dict):
            entered[name] = {
                **value,
                "files": [item["artifact_id"] for item in value.get("files") or []],
                "recordings": [item["recording_id"] for item in value.get("recordings") or []],
            }
        else:
            entered[name] = value
    return entered


def _kept_files(inputs: dict[str, Any]) -> set[str]:
    """The uploads a run holds, without transcripts: those follow the access to their recording."""
    uploads: dict[str, Any] = {
        name: value.get("files") or [] if isinstance(value, dict) else value
        for name, value in inputs.items()
    }
    return action_file_ids(uploads)


class _Joined(Exception):
    """Admission found an earlier run that answers this one-click request."""

    def __init__(self, run_id: str, kind: Literal["in_flight", "debounced", "unchanged"]):
        super().__init__(run_id)
        self.run_id, self.kind = run_id, kind


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=UTC)


async def resolve_action_workflow(
    registry: WorkflowRegistry,
    definition: ActionDefinition,
    *,
    owner: str,
    action_name: str,
    origin: str,
) -> Workflow | None:
    """Resolve only the document owner's registry and the normal workflow contract."""
    if definition.chat is not None:
        return None
    if isinstance(definition.workflow, InlineActionWorkflow):
        workflow = Workflow(
            workflow_id="wf_action_"
            + digest(encode([owner, definition.model_dump(mode="json")]))[:32],
            name=definition.label,
            owner_email=owner,
            lifecycle="ephemeral",
            steps=definition.workflow.steps,
        )
    else:
        assert isinstance(definition.workflow, str)
        registered = await registry.get(definition.workflow, owner_email=owner)
        if registered is None:
            raise ValueError(f"Action {action_name!r}: workflow is not available to the owner")
        workflow = registered
    if origin != "owner_configured" and any(step.type == "program" for step in workflow.steps):
        raise ValueError("Agent-composed actions cannot introduce program steps")
    return workflow


async def lock_act_authority(
    db: AsyncSession,
    actor: Actor,
    lineage_id: str | Sequence[str],
    project_ids: list[str | None],
) -> None:
    """Hold a reader's act permission and the lineage head until this transaction ends.

    Revisions, email-grant and feedback-grant changes lock the lineage root;
    project grant changes lock their project row (lock_resource_share_transition);
    share, guest and federation grant changes write their own rows. All are
    locked here, root first.
    ``project_ids`` names every project that can grant access: the document's
    (which authorization reads) and the one the feedback subject recorded.
    Several lineages may be deliverables or artifacts; all are locked before any
    project.
    """
    from cognis.store.document_locks import lock_document_lineages
    from cognis.store.federation_models import FederationGrantRow
    from cognis.store.feedback_models import FeedbackGuestSessionRow, FeedbackShareRow
    from cognis.store.models import ProjectRow

    lineages = [lineage_id] if isinstance(lineage_id, str) else lineage_id
    # Documents before files, the order of hold_content. A "dlv_" ID is a deliverable.
    await lock_document_lineages(
        db, DeliverableRow, [ref for ref in lineages if ref.startswith("dlv_")]
    )
    await lock_document_lineages(
        db, ArtifactRecordRow, [ref for ref in lineages if not ref.startswith("dlv_")]
    )
    if actor.user_email:
        for project_id in sorted({project for project in project_ids if project}):
            await db.get(ProjectRow, project_id, with_for_update=True, populate_existing=True)
    if actor.share_id:
        await db.get(FeedbackShareRow, actor.share_id, with_for_update=True, populate_existing=True)
    if actor.guest_session_id:
        await db.get(
            FeedbackGuestSessionRow,
            actor.guest_session_id,
            with_for_update=True,
            populate_existing=True,
        )
    if actor.grant_row_id:
        await db.get(
            FederationGrantRow,
            actor.grant_row_id,
            with_for_update=True,
            populate_existing=True,
        )


def action_identity(actor: Actor) -> str:
    """Use the audit representation without changing feedback's actor identity."""
    if actor.federated_principal_id:
        return actor.identity
    return f"user:{actor.user_email}" if actor.user_email else f"guest:{actor.guest_session_id}"


def action_run_id(actor: Actor, lineage: str, action: str, key: str) -> str:
    """Use the same identity for staging and admission."""
    return _run_id(lineage, action, action_identity(actor), key)


def _run_id(lineage: str, action: str, identity: str, key: str) -> str:
    return "run_" + digest(encode([lineage, action, identity, key]))[:32]


def _row_key_inputs(payload: dict[str, Any], action: str) -> set[str]:
    """Inputs of ``action`` that receive a row, item or checklist key, per the document."""
    from cognis.models.rich_items import ITEM_SLOTS
    from cognis.rendering.rich_pages import rich_block_roots

    found: set[str] = set()

    def keyed(mapping: Any, row_key: str) -> None:
        if isinstance(mapping, dict) and mapping.get("run") == action:
            inputs = mapping.get("inputs")
            if isinstance(inputs, dict):
                found.update(name for name, column in inputs.items() if column == row_key)

    def visit(blocks: list[Any]) -> None:
        for block in blocks:
            if not isinstance(block, dict):
                continue
            if block.get("run") == action and block.get("type") in (
                "checklist",
                "incident_checklist",
            ):
                found.add("id")
            row_key = block.get("row_key")
            if isinstance(row_key, str):
                row_action = block.get("row_action")
                if isinstance(row_action, dict) and row_action.get("run") == action:
                    found.add(str(row_action.get("input")))
                for mapping in block.get("row_actions") or []:
                    keyed(mapping, row_key)
                item = block.get("item")
                if isinstance(item, dict):
                    for slot in (*ITEM_SLOTS, "order"):
                        keyed(item.get(slot), row_key)
            for key in ("blocks", "children", "items"):
                if isinstance(block.get(key), list):
                    visit(block[key])

    for blocks, _path in rich_block_roots(payload):
        visit(blocks)
    return found


def work_finish_actions(payload: dict[str, Any]) -> dict[str, set[str | None]]:
    """The ``item.work.on_finish`` of every item list declaring a work verb, by verb.

    ``None`` stands for a list that declares the verb without ``on_finish``.
    """
    from cognis.rendering.rich_pages import rich_block_roots

    found: dict[str, set[str | None]] = {}

    def visit(blocks: list[Any]) -> None:
        for block in blocks:
            if not isinstance(block, dict):
                continue
            item = block.get("item")
            work = item.get("work") if isinstance(item, dict) else None
            if block.get("type") == "data_table" and isinstance(work, dict):
                on_finish = work.get("on_finish")
                for verb in work.get("verbs") or []:
                    if isinstance(verb, dict) and isinstance(verb.get("id"), str):
                        found.setdefault(verb["id"], set()).add(
                            on_finish if isinstance(on_finish, str) else None
                        )
            for key in ("blocks", "children", "items"):
                if isinstance(block.get(key), list):
                    visit(block[key])

    for blocks, _path in rich_block_roots(payload):
        visit(blocks)
    return found


def action_work_anchor(payload: dict[str, Any], action: str, inputs: dict[str, Any]) -> str:
    """Where an action run's work sits in its document (docs/specs/work-items.md).

    ``action:<name>``, plus ``:<key>`` when the document runs the action from a row,
    item or checklist entry: the key is the admitted value of the input the document
    maps that row key to. A caller never names the anchor itself. When the document maps
    row keys of this action to different inputs, the run's row is ambiguous and the
    work sits under the action alone.
    """
    names = _row_key_inputs(payload, action)
    if len(names) != 1:
        return f"action:{action}"
    value = inputs.get(next(iter(names)))
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, str | int | float) or value == "":
        return f"action:{action}"
    return f"action:{action}:{value}"


def document_work_origin(app: Any, lineage_id: str, anchor: str | None = None) -> WorkOrigin:
    """An installed app's document runs the app's work; any other document its own."""
    if app is not None:
        return WorkOrigin(type="app", id=app.configuration_id, anchor=anchor)
    return WorkOrigin(type="document", id=lineage_id, anchor=anchor)


def file_binding(actor: Actor, run_id: str, revision: str, name: str) -> str:
    reader = [actor.share_id, actor.guest_session_id]
    if actor.federated_principal_id:
        reader = [actor.identity]
    return digest(encode([run_id, revision, name, *reader]))


def _file_ref(row: ArtifactRecordRow) -> dict[str, Any]:
    return ActionFileRef(
        artifact_id=row.artifact_id,
        filename=row.filename,
        mime_type=row.mime_type,
        size_bytes=row.size_bytes,
    ).model_dump()


def file_size_limit(actor: Actor, definition: FileInput | IntakeInput) -> int:
    if actor.is_guest:
        return min(definition.max_bytes, ACTION_GUEST_FILE_MAX_BYTES)
    if actor.federated_principal_id:
        # A request between instances is read whole before it is believed (its hash is signed).
        return min(definition.max_bytes, ACTION_FILE_MAX_BYTES)
    return definition.max_bytes


def runs_per_minute(actor: Actor, definition: ActionDefinition) -> int:
    limit = definition.limit_per_minute or 6
    return min(limit, 4) if actor.is_guest else limit


def file_mime_allowed(field: FileInput | IntakeInput, mime: str) -> bool:
    return not field.accept or any(
        mime == pattern or (pattern.endswith("/*") and mime.startswith(pattern[:-1]))
        for pattern in field.accept
    )


class RichActions:
    """One admission boundary shared by authenticated and public action routes."""

    def __init__(
        self,
        *,
        factory: async_sessionmaker[Any],
        store: ArtifactStore,
        feedback: FeedbackService,
        data: RichDataService,
        queue: TaskQueue,
        registry: WorkflowRegistry,
        bus: EventBus,
        cluster: ClusterSignalService,
    ) -> None:
        self.factory, self.store, self.feedback = factory, store, feedback
        self.data, self.queue, self.registry, self.bus = data, queue, registry, bus
        self.cluster = cluster

    async def start(self) -> None:
        """Observe canonical terminal transitions; reads reconcile missed notifications."""
        for kind in self._event_types():
            self.bus.subscribe(kind, self._task_event)

    async def close(self) -> None:
        """Release only this service's subscribers."""
        for kind in self._event_types():
            self.bus.unsubscribe(kind, self._task_event)

    @staticmethod
    def _event_types() -> tuple[EventType, ...]:
        return (
            EventType.TASK_STARTED,
            EventType.TASK_COMPLETED,
            EventType.TASK_FAILED,
            EventType.TASK_CANCELLED,
            EventType.TASK_PAUSED,
            EventType.STEP_STARTED,
            EventType.STEP_COMPLETED,
            EventType.STEP_FAILED,
            EventType.STEP_PAUSED,
            EventType.SESSION_COMPLETED,
            EventType.SESSION_FAILED,
        )

    async def subject(self, actor: Actor, deliverable_id: str) -> str:
        """Resolve a signed-in document view through the existing source owner."""
        resolved = await self.feedback.sources.resolve(
            actor,
            feedback_dto.ResolveSourceRequest(
                source=feedback_dto.DocumentSourceRef(kind="document", content_ref=deliverable_id),
                context=feedback_dto.StandaloneFeedbackContext(kind="standalone"),
            ),
        )
        return resolved.subject_id

    async def read(
        self, actor: Actor, subject_id: str, *, act: bool = False
    ) -> tuple[
        Any,
        DeliverableRow,
        ActionSurface,
        feedback_dto.FeedbackCapabilities,
    ]:
        async with self.factory() as db:
            subject, caps = await self.feedback.sources.authorize(
                db, actor, subject_id, "act" if act else "read"
            )
            if subject.lineage_id is None or subject.source.get("kind") != "document":
                raise FeedbackError(404, "not_found", "Deliverable not found")
            head = await get_deliverable_lineage_head(db, subject.lineage_id)
            if head is None:
                raise FeedbackError(404, "not_found", "Deliverable not found")
            if actor.federated_principal_id:
                surface: ActionSurface = "federated"
            elif actor.share_id:
                surface = "link"
            elif actor.user_email == subject.owner_email:
                surface = "owner"
            else:
                # The current project, as authorization reads it, not the subject's snapshot.
                _, membership = await resolve_project_role_by_id(
                    db, head.project_id, actor.user_email or ""
                )
                surface = "project" if membership.role is not None else "grant"
        return subject, head, surface, caps

    async def run(
        self,
        actor: Actor,
        subject_id: str,
        viewed_id: str,
        action_name: str,
        request: ActionRunRequest,
        admits: Callable[[DeliverableRow], bool] | None = None,
        authorize: Callable[[AsyncSession, str], Awaitable[None]] | None = None,
        *,
        work_finish: bool = False,
    ) -> ActionRunResponse:
        """Admit once, before dispatch, with no caller authority over owner execution.

        ``admits`` lets a caller add a policy over the exact revision that admission
        then requires to still be the lineage head (the document chat's own action list).
        ``authorize`` rechecks a caller's own authority over that head inside the
        admission transaction (an agent's write access), raising FeedbackError to refuse.
        ``work_finish`` marks the server's finish hook (core/work_finish_hooks.py): an
        action an item list declares as ``on_finish`` runs only that way, so no reader,
        chat or agent can record a result the work did not have.
        """
        request_bytes = len(encode(request.model_dump(mode="json")))
        if request_bytes > INTAKE_REQUEST_MAX_BYTES:
            raise FeedbackError(422, "inputs_too_large", "Action inputs exceed the size limit")
        subject, head, surface, _ = await self.read(actor, subject_id, act=True)
        unchanged = request.retry_of is not None and not request.inputs
        if request.retry_of is not None and unchanged:
            request = request.model_copy(
                update={"idempotency_key": _retry_key(request.retry_of), "item_label": None}
            )
        run_id = action_run_id(actor, subject.lineage_id, action_name, request.idempotency_key)
        async with self.factory() as db:
            existing = await db.get(DeliverableActionRun, run_id)
            viewed = await get_deliverable(db, viewed_id)
        if existing:
            _check_key_binding(existing, request)
            if existing.submission_id and existing.status in {"pending", "queued"}:
                await self.feedback.submissions.dispatch(
                    Actor.user(subject.owner_email),
                    existing.submission_id,
                )
            return await self.get(actor, subject_id, run_id)
        failed: DeliverableActionRun | None = None
        if request.retry_of is not None:
            failed, request = await self._retry_request(
                actor, head, action_name, request, unchanged=unchanged
            )
            if unchanged:
                # The same data runs on the document as it is now, whichever revision failed.
                viewed = head
        kept_files = _kept_files(failed.inputs) if failed is not None else set()
        undone: tuple[DeliverableActionRun, ActionUndo] | None = None
        if request.undo_of is not None:
            undone, request = await self._undo_request(
                actor, subject.lineage_id, action_name, request
            )
        if (
            viewed is None
            or viewed.lineage_id != head.lineage_id
            or not deliverable_row_is_readable(viewed)
        ):
            raise FeedbackError(404, "not_found", "Deliverable not found")
        await hydrate_deliverable_payload(head, self.store)
        if admits is not None and not admits(head):
            raise FeedbackError(403, "action_not_declared", "This action is not available here")
        if viewed.deliverable_id != head.deliverable_id:
            await hydrate_deliverable_payload(viewed, self.store)
            previous = (viewed.rich_payload or {}).get("actions", {}).get(action_name)
            current = (head.rich_payload or {}).get("actions", {}).get(action_name)
            if previous is None or previous != current:
                raise FeedbackError(
                    409,
                    "action_changed",
                    "This action changed; reload the document",
                    details={"latest_deliverable_id": head.deliverable_id},
                )
        actions = ACTION_ADAPTER.validate_python((head.rich_payload or {}).get("actions", {}))
        definition = actions.get(action_name)
        if definition is None:
            raise FeedbackError(404, "not_found", "Action not found")
        if definition.person_only:
            raise FeedbackError(
                409, "action_removed", "This action was removed; update the app this belongs to"
            )
        finish_actions = set().union(*work_finish_actions(head.rich_payload or {}).values())
        if (action_name in finish_actions) != work_finish:
            raise FeedbackError(
                403, "action_not_declared", "This action runs only when board work finishes"
            )
        if request_bytes > ACTION_REQUEST_MAX_BYTES and not any(
            isinstance(field, IntakeInput) for field in definition.inputs.values()
        ):
            raise FeedbackError(422, "inputs_too_large", "Action inputs exceed the size limit")
        origin = str((head.render_metadata or {}).get("actions_origin", "agent_composed"))
        try:
            workflow = await resolve_action_workflow(
                self.registry,
                definition,
                owner=subject.owner_email,
                action_name=action_name,
                origin=origin,
            )
        except ValueError as exc:
            raise FeedbackError(
                409, "action_unavailable", "The action workflow is unavailable"
            ) from exc
        if not head.owner_agent_id:
            raise FeedbackError(409, "missing_owner_agent", "The document has no execution agent")
        try:
            evaluated = await self.data.evaluate(
                head, request.params, strict=True, action=action_name, inputs=request.inputs
            )
        except EvaluationError as exc:
            raise FeedbackError(
                422, "invalid_inputs", "Action inputs or parameters are invalid"
            ) from exc
        assert evaluated.inputs is not None
        missing = unmet_require_any(definition, evaluated.inputs)
        if missing is not None:
            raise FeedbackError(
                422, "missing_inputs", f"Provide at least one of: {', '.join(missing)}."
            )
        files: list[ArtifactRecordRow] = []
        recordings: list[str] = []
        try:
            async with self.factory() as db:
                for name, field in definition.inputs.items():
                    if isinstance(field, FileInput):
                        refs = []
                        for artifact_id in evaluated.inputs[name]:
                            row = await db.get(ArtifactRecordRow, artifact_id)
                            if failed is not None and artifact_id in kept_files:
                                self._validate_kept_file(row, actor, failed, field)
                            else:
                                self._validate_file(
                                    row,
                                    actor,
                                    run_id,
                                    head.deliverable_id,
                                    name,
                                    field,
                                    subject.owner_email,
                                )
                            assert row is not None
                            files.append(row)
                            refs.append(_file_ref(row))
                        evaluated.inputs[name] = refs
                    elif isinstance(field, IntakeInput):
                        value = evaluated.inputs[name]
                        intake_files = []
                        for artifact_id in value["files"]:
                            row = await db.get(ArtifactRecordRow, artifact_id)
                            if failed is not None and artifact_id in kept_files:
                                self._validate_kept_file(row, actor, failed, field)
                            else:
                                try:
                                    self._validate_file(
                                        row,
                                        actor,
                                        run_id,
                                        head.deliverable_id,
                                        name,
                                        field,
                                        subject.owner_email,
                                    )
                                except FeedbackError as exc:
                                    # Anything but the caller's own upload for this run,
                                    # including another person's file, is refused alike.
                                    raise FeedbackError(
                                        403, "file_not_allowed", "A file is not available to you"
                                    ) from exc
                            assert row is not None
                            files.append(row)
                            intake_files.append(_file_ref(row))
                        value["files"] = intake_files
                        recordings.extend(value["recordings"])
            files.extend(
                await self._intake_recordings(
                    actor, run_id, head.deliverable_id, subject.owner_email, definition, evaluated
                )
            )
        except FeedbackError:
            async with self.factory() as db:
                winner = await db.get(DeliverableActionRun, run_id)
            if winner is not None:
                _check_key_binding(winner, request)
                return await self.get(actor, subject_id, run_id)
            raise
        context = DeliverableActionContext(
            run_id=run_id,
            triggered_by=action_identity(actor),
            deliverable_id=head.deliverable_id,
            action=action_name,
            surface=surface,
            inputs=evaluated.inputs,
            params=evaluated.params,
            sources={name: ref.artifact_id for name, ref in evaluated.source_vector.items()},
        )
        reuse_digest = (
            canonical_workflow_digest(workflow)
            if definition.idempotent and not definition.confirm_in_view and workflow is not None
            else None
        )
        if not definition.confirm_in_view:
            # A chat run's audit status follows its receipt only when read; refresh the
            # caller's unsettled ones (receipt reads stay outside admission) so a
            # finished run is not joined as in flight.
            async with self.factory() as db:
                unsettled = (
                    await db.scalars(
                        select(DeliverableActionRun).where(
                            DeliverableActionRun.lineage_id == head.lineage_id,
                            DeliverableActionRun.action == action_name,
                            DeliverableActionRun.triggered_by == context.triggered_by,
                            DeliverableActionRun.task_id.is_(None),
                            DeliverableActionRun.status.not_in(_TERMINAL_RUN),
                        )
                    )
                ).all()
            for pending in unsettled:
                await self._sync(pending)

        async def admit(
            db: AsyncSession,
            task_id: str | None,
            submission_id: str | None,
            conversation_id: str | None = None,
        ) -> None:
            # Execution creation owns this audit and its rate bucket in one
            # transaction; stable task/packet identity is the only duplicate ledger.
            # The locks make the head and permission checks hold until commit.
            await lock_act_authority(
                db, actor, subject.lineage_id, [subject.project_id, head.project_id]
            )
            await self.feedback.sources.authorize(db, actor, subject_id, "act")
            latest = await get_deliverable_lineage_head(db, subject.lineage_id)
            if latest is None or latest.deliverable_id != head.deliverable_id:
                raise FeedbackError(
                    409,
                    "action_changed",
                    "The document changed; reload before running",
                    details={"latest_deliverable_id": latest.deliverable_id if latest else None},
                )
            if authorize is not None:
                await authorize(db, head.deliverable_id)
            # Under the admission transaction: a recording shared with the caller a moment
            # ago may have been unshared since its transcript was copied.
            for recording_id in recordings:
                if await readable_recording(db, recording_id, actor.user_email or "") is None:
                    raise FeedbackError(
                        403, "recording_not_allowed", "A recording is not available to you"
                    )
            if undone is not None:
                # Under the lineage lock: a concurrent change or undo of the item wins.
                blocked = await self._undo_blocked(db, *undone)
                if blocked is not None:
                    raise FeedbackError(409, "undo_unavailable", _UNDO_REFUSALS[blocked])
            if failed is not None and failed.task_id is not None:
                # Locked: resuming the failed task itself must not run beside this.
                task_status = await db.scalar(
                    select(Task.status).where(Task.task_id == failed.task_id).with_for_update()
                )
                if task_status not in {None, "failed", "cancelled"}:
                    raise FeedbackError(409, "not_a_failure", _NOT_A_FAILURE)
            # An undo is its own run: joining an identical direct run would record no reversal.
            # A finish run records one result; joining another result's run would drop it.
            # A retry would join the very run it tries again.
            if (
                not definition.confirm_in_view
                and undone is None
                and failed is None
                and not work_finish
            ):
                # Under the lineage lock, so identical concurrent requests serialize here.
                await self._join_identical(db, head, context, evaluated.source_vector, reuse_digest)
            # Adoption competes with expiry cleanup through the same conditional
            # update. Run/task creation owns commit, so rejection releases every file.
            for row in files:
                if failed is not None and row.artifact_id in kept_files:
                    # The new run takes the file over: a file belongs to one run at a time.
                    binding = (row.source_anchor or "").split(":", 1)[1]
                    moved = await db.scalar(
                        update(ArtifactRecordRow)
                        .where(
                            ArtifactRecordRow.artifact_id == row.artifact_id,
                            ArtifactRecordRow.status == "attached",
                            ArtifactRecordRow.deleted_at.is_(None),
                            ArtifactRecordRow.source_anchor == row.source_anchor,
                        )
                        .values(
                            source_anchor=f"{run_id}:{binding}",
                            owner_agent_id=head.owner_agent_id,
                            conversation_id=conversation_id or head.conversation_id,
                            project_id=head.project_id,
                        )
                        .returning(ArtifactRecordRow.artifact_id)
                    )
                    if moved is None:
                        raise FeedbackError(409, "upload_unavailable", _FILE_TAKEN)
                    continue
                adopted = await db.scalar(
                    update(ArtifactRecordRow)
                    .where(
                        ArtifactRecordRow.artifact_id == row.artifact_id,
                        ArtifactRecordRow.status == "temporary",
                        ArtifactRecordRow.purpose == "action_input",
                        ArtifactRecordRow.source_anchor == row.source_anchor,
                        ArtifactRecordRow.expires_at > datetime.now(UTC),
                        ArtifactRecordRow.content_hash == row.content_hash,
                    )
                    .values(
                        status="attached",
                        expires_at=None,
                        source_anchor=f"{run_id}:{row.source_anchor}",
                        owner_email=subject.owner_email,
                        owner_agent_id=head.owner_agent_id,
                        conversation_id=conversation_id or head.conversation_id,
                        project_id=head.project_id,
                        message_role="user",
                    )
                    .returning(ArtifactRecordRow.artifact_id)
                )
                if adopted is None:
                    raise FeedbackError(
                        409, "upload_unavailable", "An action upload expired or was already used"
                    )
            db.add(
                DeliverableActionRun(
                    run_id=run_id,
                    lineage_id=head.lineage_id,
                    deliverable_id=head.deliverable_id,
                    action=action_name,
                    triggered_by=action_identity(actor),
                    surface=surface,
                    share_id=actor.share_id,
                    guest_label=actor.label
                    if actor.is_external and actor.user_email is None
                    else None,
                    inputs=context.inputs,
                    params=context.params,
                    item_label=request.item_label,
                    undo_of=undone[0].run_id if undone is not None else None,
                    status="queued",
                    task_id=task_id,
                    submission_id=submission_id,
                )
            )
            await self.feedback.public.rate(
                actor,
                f"action:{subject.lineage_id}:{action_name}",
                runs_per_minute(actor, definition),
                db=db,
            )
            await db.flush()

        try:
            if workflow is not None:
                await self._workflow(
                    run_id,
                    head,
                    subject.owner_email,
                    workflow,
                    origin,
                    context,
                    definition.label,
                    admit,
                )
            else:
                assert definition.chat is not None
                await self._chat(run_id, subject.owner_email, head, definition, context, admit)
        except _Joined as joined:
            # Nothing was created: the transaction that found the earlier run rolled back.
            response = await self.get(actor, subject_id, joined.run_id)
            return response.model_copy(update={"joined": joined.kind})
        except (IntegrityError, FeedbackError) as exc:
            if isinstance(exc, FeedbackError) and exc.code not in {
                "idempotency_conflict",
                "upload_unavailable",
            }:
                raise
            # A concurrent retry can lose the task/submission PK race. The execution
            # pointer is committed with creation, so only that exact winner is reused.
            async with self.factory() as db:
                winner = await db.get(DeliverableActionRun, run_id)
                if winner is None or not (winner.task_id or winner.submission_id):
                    raise
        # A concurrent request under the same key may have created the run instead.
        async with self.factory() as db:
            created = await db.get(DeliverableActionRun, run_id)
        if created is not None:
            _check_key_binding(created, request)
        await self._changed(run_id)
        return await self.get(actor, subject_id, run_id)

    @staticmethod
    async def _join_identical(
        db: AsyncSession,
        head: DeliverableRow,
        context: DeliverableActionContext,
        sources: dict[str, SourceRevision],
        reuse_digest: str | None,
    ) -> None:
        """Raise _Joined when an earlier run by the same caller answers this request.

        Identical means the same action, inputs and evaluated params. A queued or
        running identical run is joined; one admitted within the debounce window is
        joined whatever its outcome. Only an opted-in workflow may reuse the
        latest completed run, and only if its pinned definition, inputs, params,
        and document and source revisions still qualify.
        """
        mine = (
            DeliverableActionRun.lineage_id == head.lineage_id,
            DeliverableActionRun.action == context.action,
            DeliverableActionRun.triggered_by == context.triggered_by,
        )
        now = datetime.now(UTC)
        # Unsettled rows (the row status lags its task) and the debounce window,
        # however many other runs the caller started meanwhile.
        candidates = (
            await db.scalars(
                select(DeliverableActionRun).where(
                    *mine,
                    DeliverableActionRun.status.not_in(_TERMINAL_RUN)
                    | (DeliverableActionRun.created_at >= now - ONE_CLICK_DEBOUNCE),
                )
            )
        ).all()
        for row in sorted(candidates, key=lambda item: _aware(item.created_at), reverse=True):
            if row.inputs != context.inputs or row.params != context.params:
                continue
            task = await db.get(Task, row.task_id) if row.task_id else None
            submission = (
                await db.get(FeedbackSubmissionRow, row.submission_id)
                if task is None and row.submission_id
                else None
            )
            # A chat run whose submission was rejected never runs, whatever its audit says.
            rejected = submission is not None and submission.delivery == "rejected"
            status = task.status if task is not None else row.status
            if status not in _TERMINAL_RUN and not rejected:
                raise _Joined(row.run_id, "in_flight")
            if _aware(row.created_at) >= now - ONE_CLICK_DEBOUNCE:
                raise _Joined(row.run_id, "debounced")
        if reuse_digest is None:
            return
        # Compare with what actually ran, not the current definition under the same ID.
        completed = (
            await db.execute(
                select(
                    DeliverableActionRun,
                    Task.workflow_state["effective_workflow_digest"].as_string(),
                )
                .join(Task, Task.task_id == DeliverableActionRun.task_id)
                .where(*mine, Task.status == "completed")
                .order_by(DeliverableActionRun.created_at.desc())
                .limit(1)
            )
        ).one_or_none()
        if completed is None:
            return
        latest, pinned_digest = completed
        if (
            pinned_digest != reuse_digest
            or latest.inputs != context.inputs
            or latest.params != context.params
        ):
            return
        # A revision created shortly before admission may have committed after the
        # run read its sources, so the run did not necessarily see it.
        admitted = _aware(latest.created_at) - ONE_CLICK_DEBOUNCE
        own_sessions = select(StepRun.session_id).where(
            StepRun.task_id == latest.task_id, StepRun.session_id.is_not(None)
        )
        newer_document = await db.scalar(
            select(DeliverableRow.deliverable_id)
            .where(
                DeliverableRow.lineage_id == head.lineage_id,
                DeliverableRow.deliverable_id != latest.deliverable_id,
                DeliverableRow.created_at > admitted,
                DeliverableRow.session_id.is_(None)
                | DeliverableRow.session_id.not_in(own_sessions),
            )
            .limit(1)
        )
        if newer_document is not None:
            return
        lineages = {source.lineage_id for source in sources.values()}
        if lineages:
            newer = await db.scalar(
                select(ArtifactRecordRow.artifact_id)
                .where(
                    (ArtifactRecordRow.lineage_id.in_(lineages))
                    | (ArtifactRecordRow.artifact_id.in_(lineages)),
                    ArtifactRecordRow.created_at > admitted,
                    ArtifactRecordRow.session_id.is_(None)
                    | ArtifactRecordRow.session_id.not_in(own_sessions),
                )
                .limit(1)
            )
            if newer is not None:
                return
        raise _Joined(latest.run_id, "unchanged")

    async def upload(
        self,
        actor: Actor,
        subject_id: str,
        viewed_id: str,
        action: str,
        name: str,
        key: str,
        filename: str,
        mime: str,
        size: int,
        chunks: AsyncIterator[bytes],
        slot: int = 0,
    ) -> ActionFileRef:
        """Stage bounded bytes under current action permission and submission identity."""
        from cognis.artifacts.store import sanitize_artifact_filename

        if not 1 <= len(key) <= 128:
            raise FeedbackError(422, "invalid_key", "Invalid idempotency key")
        subject, head, _, _ = await self.read(actor, subject_id, act=True)
        if head.deliverable_id != viewed_id:
            raise FeedbackError(409, "action_changed", "Reload the document before uploading")
        await hydrate_deliverable_payload(head, self.store)
        definition = ACTION_ADAPTER.validate_python(
            (head.rich_payload or {}).get("actions", {})
        ).get(action)
        field = definition.inputs.get(name) if definition else None
        if not isinstance(field, FileInput | IntakeInput):
            raise FeedbackError(422, "invalid_input", "File input not found")
        assert definition is not None
        if not 0 <= slot < field.max_files:
            raise FeedbackError(422, "too_many_files", "File slot exceeds the input limit")
        mime = mime.split(";", 1)[0].strip().lower()
        # HEIF photos are stored as JPEG, so an input that takes JPEG takes them whatever
        # type the browser declared; their bytes decide below.
        converts = file_mime_allowed(field, "image/jpeg")
        if not (converts or file_mime_allowed(field, mime)):
            raise FeedbackError(422, "invalid_mime", "This file type is not accepted")
        limit = file_size_limit(actor, field)
        if size < 1 or size > limit:
            raise FeedbackError(413, "file_too_large", f"File must be between 1 and {limit} bytes")
        run_id = action_run_id(actor, subject.lineage_id, action, key)
        binding = file_binding(actor, run_id, viewed_id, name)
        artifact_id = "art_" + digest(encode([binding, slot]))[:32]
        async with self.factory() as db:
            previous = await db.get(ArtifactRecordRow, artifact_id)
        if previous is not None:
            if not previous.content_hash:
                raise FeedbackError(
                    409, "upload_in_progress", "Upload is still in progress. Try again."
                )
            if previous.status == "attached":
                run = await self.get(actor, subject_id, run_id)
                if artifact_id in action_file_ids(run.inputs):
                    return ActionFileRef(
                        artifact_id=previous.artifact_id,
                        filename=previous.filename,
                        mime_type=previous.mime_type,
                        size_bytes=previous.size_bytes,
                    )
            self._validate_file(
                previous, actor, run_id, viewed_id, name, field, subject.owner_email
            )
            return ActionFileRef(
                artifact_id=previous.artifact_id,
                filename=previous.filename,
                mime_type=previous.mime_type,
                size_bytes=previous.size_bytes,
            )
        # One submission may stage every upload slot it declares, so uploads have their own
        # action-wide budget: the action's rate times all its slots, apart from the run rate.
        await self.feedback.public.rate(
            actor,
            f"action-upload:{subject.lineage_id}:{action}",
            runs_per_minute(actor, definition)
            * sum(
                slot.max_files
                for slot in definition.inputs.values()
                if isinstance(slot, FileInput | IntakeInput)
            ),
        )
        total = 0
        # The first bytes tell a HEIF photo apart whatever type the browser declared.
        prefix = b""
        async for chunk in chunks:
            prefix += chunk
            if len(prefix) >= 12:
                break

        async def bounded() -> AsyncIterator[bytes]:
            nonlocal total

            async def received() -> AsyncIterator[bytes]:
                if prefix:
                    yield prefix
                async for chunk in chunks:
                    yield chunk

            async for chunk in received():
                total += len(chunk)
                if total > limit:
                    raise FeedbackError(413, "file_too_large", f"File exceeds {limit} bytes")
                yield chunk
            if not total:
                raise FeedbackError(422, "empty_file", "File is empty")

        upload: AsyncIterator[bytes] = bounded()
        heif = converts and is_heif(prefix)
        if not heif and not file_mime_allowed(field, mime):
            raise FeedbackError(422, "invalid_mime", "This file type is not accepted")
        if heif:
            original = b"".join([chunk async for chunk in upload])
            try:
                converted = await heif_to_jpeg(original)
            except (TimeoutError, RenderWorkerError) as exc:
                logger.info(
                    "Action upload HEIF conversion failed: action=%s input=%s error=%s",
                    action,
                    name,
                    getattr(exc, "category", type(exc).__name__),
                )
                raise FeedbackError(
                    422, "invalid_image", "The photo could not be converted to JPEG"
                ) from exc
            del original
            if len(converted) > limit:
                raise FeedbackError(413, "file_too_large", f"File exceeds {limit} bytes")

            async def single() -> AsyncIterator[bytes]:
                yield converted

            upload, mime, size = single(), "image/jpeg", len(converted)
            filename = (filename.rsplit(".", 1)[0] if "." in filename else filename) + ".jpg"

        async def validate_image(row: ArtifactRecordRow) -> None:
            if not mime.startswith("image/"):
                return
            from PIL import Image, UnidentifiedImageError

            content, _ = await self.store.async_load(row.namespace, row.object_id, row.filename)

            def verify_image() -> None:
                with Image.open(io.BytesIO(content)) as image:
                    # iPhone photos with an HDR gain map are MPO: a JPEG with extra images.
                    actual = {Image.MIME.get(image.format or "")}
                    if image.format == "MPO":
                        actual.add("image/jpeg")
                    if mime not in actual:
                        raise ValueError("Image MIME does not match its bytes")
                    image.verify()

            try:
                await asyncio.to_thread(verify_image)
            except (
                UnidentifiedImageError,
                OSError,
                ValueError,
                Image.DecompressionBombError,
            ) as exc:
                raise FeedbackError(
                    422, "invalid_mime", "The file is not a valid image of this type"
                ) from exc

        try:
            row = await stage_attachment(
                factory=self.factory,
                store=self.store,
                artifact_id=artifact_id,
                filename=sanitize_artifact_filename(filename, default="attachment"),
                mime_type=mime,
                kind="image" if mime.startswith("image/") else "file",
                size_bytes=size,
                chunks=upload,
                owner_email=subject.owner_email,
                author_email=actor.user_email,
                purpose="action_input",
                binding=binding,
                validate=validate_image,
            )
        except IntegrityError as exc:
            raise FeedbackError(
                409, "upload_in_progress", "Upload is still in progress. Try again."
            ) from exc
        return ActionFileRef(
            artifact_id=row.artifact_id,
            filename=row.filename,
            mime_type=row.mime_type,
            size_bytes=row.size_bytes,
        )

    async def file_url(
        self, actor: Actor, subject_id: str, run_id: str, artifact_id: str
    ) -> dict[str, str]:
        """Expose only an input of a run the caller can currently read."""
        # Signed URLs count when issued; fetching them records nothing.
        row = await self._run_file(actor, subject_id, run_id, artifact_id)
        return {
            "url": self.store.get_public_url(
                row.namespace,
                row.object_id,
                row.filename,
                ttl_seconds=300,
                mode="view"
                if classify_artifact_preview(row.filename, row.mime_type) == "image"
                and supports_artifact_view(row.filename, row.mime_type)
                else "download",
            )
        }

    async def file_content(
        self, actor: Actor, subject_id: str, run_id: str, artifact_id: str
    ) -> tuple[ActionFileRef, bytes]:
        """Return the same file itself, for a reader who cannot open a URL of this instance."""
        row = await self._run_file(actor, subject_id, run_id, artifact_id)
        try:
            content, _ = await self.store.async_load(row.namespace, row.object_id, row.filename)
        except FileNotFoundError as exc:
            raise FeedbackError(404, "not_found", "Action file not found") from exc
        return ActionFileRef.model_validate(_file_ref(row)), content

    async def _run_file(
        self, actor: Actor, subject_id: str, run_id: str, artifact_id: str
    ) -> ArtifactRecordRow:
        run = await self.get(actor, subject_id, run_id)
        if artifact_id not in action_file_ids(run.inputs):
            raise FeedbackError(404, "not_found", "Action file not found")
        async with self.factory() as db:
            row: ArtifactRecordRow | None = await db.get(ArtifactRecordRow, artifact_id)
        if row is None or row.purpose != "action_input" or row.status != "attached":
            raise FeedbackError(404, "not_found", "Action file not found")
        note_content_access(
            "artifact", row.artifact_id, "public" if actor.is_external else "person"
        )
        return row

    @staticmethod
    def _validate_file(
        row: ArtifactRecordRow | None,
        actor: Actor,
        run_id: str,
        revision: str,
        name: str,
        field: FileInput | IntakeInput,
        owner: str,
    ) -> None:
        if (
            row is None
            or row.status != "temporary"
            or row.purpose != "action_input"
            or row.source_anchor != file_binding(actor, run_id, revision, name)
            or row.owner_email != owner
            or not row.content_hash
            or row.expires_at is None
            or row.expires_at.replace(tzinfo=UTC) <= datetime.now(UTC)
            or row.size_bytes > file_size_limit(actor, field)
            or not file_mime_allowed(field, row.mime_type)
        ):
            raise FeedbackError(422, "invalid_upload", "Invalid or expired action upload")

    @staticmethod
    def _validate_kept_file(
        row: ArtifactRecordRow | None,
        actor: Actor,
        failed: DeliverableActionRun,
        field: FileInput | IntakeInput,
    ) -> None:
        """A file of the failed run, still there, unused by a newer one and still accepted."""
        if row is None or row.status != "attached" or not artifact_row_is_live(row):
            raise FeedbackError(
                409, "upload_unavailable", "A file sent with this is gone. Choose it again."
            )
        if not (row.source_anchor or "").startswith(f"{failed.run_id}:"):
            raise FeedbackError(409, "upload_unavailable", _FILE_TAKEN)
        if row.size_bytes > file_size_limit(actor, field) or not file_mime_allowed(
            field, row.mime_type
        ):
            raise FeedbackError(
                422, "invalid_inputs", "This action no longer takes a file sent with it."
            )

    async def _intake_recordings(
        self,
        actor: Actor,
        run_id: str,
        revision: str,
        owner: str,
        definition: ActionDefinition,
        evaluated: Any,
    ) -> list[ArtifactRecordRow]:
        """Resolve each intake recording the caller may read to a run-bound transcript copy.

        The workflow runs with the app owner's authority, not the caller's, so it gets a
        copy of the transcript text staged like an upload for this run instead of the
        recording. A recording without a transcript yet is handed over as its ID with
        ``transcript_pending``.
        """
        staged: list[ArtifactRecordRow] = []
        for name, field in definition.inputs.items():
            if not isinstance(field, IntakeInput):
                continue
            value = evaluated.inputs[name]
            resolved = []
            for recording_id in value["recordings"]:
                async with self.factory() as db:
                    readable = await readable_recording(db, recording_id, actor.user_email or "")
                    transcript = (
                        await db.get(ArtifactRecordRow, readable[0].transcript_artifact_id)
                        if readable is not None and readable[0].transcript_artifact_id
                        else None
                    )
                if readable is None or actor.user_email is None:
                    raise FeedbackError(
                        403, "recording_not_allowed", "A recording is not available to you"
                    )
                text = (
                    await agent_text(self.factory, self.store, recording_id)
                    if transcript is not None and artifact_row_is_live(transcript)
                    else None
                )
                if text is None:
                    resolved.append({"recording_id": recording_id, "transcript_pending": True})
                    continue
                body = ("\n".join([text[0], "", *text[1]]) + "\n").encode()
                # Its own anchor: a copy left by a refused admission never passes as an upload
                # of ``files``, which would skip the recording check at admission.
                binding = f"{file_binding(actor, run_id, revision, name)}:recording"
                assert transcript is not None
                artifact_id = (
                    "art_"
                    + digest(encode([binding, recording_id, transcript.artifact_id, len(body)]))[
                        :32
                    ]
                )
                async with self.factory() as db:
                    row = await db.get(ArtifactRecordRow, artifact_id)
                if row is None:

                    async def chunks(data: bytes = body) -> AsyncIterator[bytes]:
                        yield data

                    try:
                        await stage_attachment(
                            factory=self.factory,
                            store=self.store,
                            artifact_id=artifact_id,
                            filename=f"transcript-{recording_id}.txt",
                            mime_type="text/plain",
                            kind="file",
                            size_bytes=len(body),
                            chunks=chunks(),
                            owner_email=owner,
                            author_email=actor.user_email,
                            purpose="action_input",
                            binding=binding,
                        )
                    except IntegrityError as exc:
                        raise FeedbackError(
                            409, "upload_in_progress", "Upload is still in progress. Try again."
                        ) from exc
                    async with self.factory() as db:
                        row = await db.get(ArtifactRecordRow, artifact_id)
                assert row is not None
                if row.status != "temporary" or not row.content_hash:
                    raise FeedbackError(
                        409, "upload_in_progress", "Upload is still in progress. Try again."
                    )
                staged.append(row)
                resolved.append(
                    {
                        "recording_id": recording_id,
                        "transcript_pending": False,
                        "transcript": _file_ref(row),
                    }
                )
            value["recordings"] = resolved
        return staged

    async def _workflow(
        self,
        run_id: str,
        head: DeliverableRow,
        owner: str,
        workflow: Workflow,
        origin: str,
        context: DeliverableActionContext,
        label: str,
        admit: Callable[[AsyncSession, str | None, str | None], Awaitable[None]],
    ) -> None:
        lineage_id = head.lineage_id or head.deliverable_id
        async with self.factory() as db:
            run = await db.get(DeliverableActionRun, run_id)
            if run is not None and run.task_id:
                return
            app = await app_owner(db, ("rich_document",), lineage_id)
        work_origin = document_work_origin(
            app,
            lineage_id,
            action_work_anchor(head.rich_payload or {}, context.action, context.inputs),
        )
        state = pin_effective_workflow(WorkflowState(action_context=context), workflow)
        assert head.owner_agent_id is not None

        async def attach(db: AsyncSession, task: Task) -> None:
            if workflow.lifecycle == "ephemeral":
                await insert_row_if_absent(
                    db,
                    cast(Table, WorkflowRow.__table__),
                    {
                        "workflow_id": workflow.workflow_id,
                        "name": workflow.name,
                        "owner_email": owner,
                        "lifecycle": "ephemeral",
                        "definition": workflow.model_dump(mode="json", exclude_none=True),
                    },
                    index_elements=["workflow_id"],
                )
            task.workflow_state = state.model_dump(mode="json")
            await admit(db, task.task_id, None)

        await self.queue.submit(
            task_id="task_" + run_id.removeprefix("run_"),
            created_by=owner,
            agent_id=head.owner_agent_id,
            creation_origin=origin,
            title=label,
            description=f"Run the published deliverable action: {label}",
            source_type="deliverable_action",
            source_ref=run_id,
            queue_name="actions",
            project_id=head.project_id,
            workflow_id=workflow.workflow_id,
            interaction_mode_override="step_requests",
            delivery=TaskDelivery(mode="silent"),
            completion_delivery=CompletionDeliveryPolicy(
                completion_mode_family=CompletionModeFamily.DIRECT,
                allow_silent_completion=True,
            ),
            creation_participant=attach,
            origin=work_origin,
        )

    async def _chat(
        self,
        run_id: str,
        owner: str,
        head: DeliverableRow,
        definition: ActionDefinition,
        context: DeliverableActionContext,
        admit: Callable[[AsyncSession, str | None, str | None, str | None], Awaitable[None]],
    ) -> None:
        assert head.owner_agent_id is not None
        # One conversation per lineage, action and caller. Earlier runs link it through
        # their submission; conversations that published the lineage are never targets.
        producers = select(DeliverableRow.conversation_id).where(
            DeliverableRow.lineage_id == head.lineage_id,
            DeliverableRow.conversation_id.is_not(None),
        )
        async with self.factory() as db:
            reusable = await db.scalar(
                select(Conversation.conversation_id)
                .join(
                    FeedbackSubmissionRow,
                    FeedbackSubmissionRow.destination_conversation_id
                    == Conversation.conversation_id,
                )
                .join(
                    DeliverableActionRun,
                    DeliverableActionRun.submission_id == FeedbackSubmissionRow.submission_id,
                )
                .where(
                    DeliverableActionRun.lineage_id == head.lineage_id,
                    DeliverableActionRun.action == context.action,
                    DeliverableActionRun.triggered_by == context.triggered_by,
                    Conversation.user_email == owner,
                    Conversation.agent_id == head.owner_agent_id,
                    Conversation.status == "active",
                    Conversation.conversation_id.not_in(producers),
                    Conversation.project_id == head.project_id
                    if head.project_id
                    else Conversation.project_id.is_(None),
                )
                .order_by(DeliverableActionRun.created_at.desc())
                .limit(1)
            )
        destination: feedback_dto.ConversationDestination | feedback_dto.NewFollowupDestination
        if reusable is not None:
            destination = feedback_dto.ConversationDestination(
                kind="existing_followup", conversation_id=reusable
            )
        else:
            destination = feedback_dto.NewFollowupDestination(
                kind="new_followup",
                agent_id=head.owner_agent_id,
                project_id=head.project_id,
                title=f"{head.title or 'Deliverable'} · {definition.label}"[:200],
            )

        async def attach(db: AsyncSession, submission: FeedbackSubmissionRow) -> None:
            await admit(db, None, submission.submission_id, submission.destination_conversation_id)

        receipt = await self.feedback.submissions.prepare_action(
            owner=owner,
            agent_id=head.owner_agent_id,
            deliverable_id=head.deliverable_id,
            destination=destination,
            run_id=run_id,
            instruction=definition.chat or "",
            # The packet carries the server-derived anchor, so work the chat turn starts
            # sits under this action (and row) like a workflow run's.
            context={
                **context.model_dump(mode="json"),
                "work_anchor": action_work_anchor(
                    head.rich_payload or {}, context.action, context.inputs
                ),
            },
            creation_participant=attach,
        )
        await self.feedback.submissions.dispatch(
            Actor.user(owner),
            receipt.submission_id,
        )

    async def get(self, actor: Actor, subject_id: str, run_id: str) -> ActionRunResponse:
        """Read one run under current document access and reconcile canonical state."""
        subject, _, _, caps = await self.read(actor, subject_id)
        async with self.factory() as db:
            row = await db.get(DeliverableActionRun, run_id)
            if (
                row is None
                or row.lineage_id != subject.lineage_id
                or (
                    (actor.is_external or actor.user_email != subject.owner_email)
                    and row.triggered_by != action_identity(actor)
                )
            ):
                raise FeedbackError(404, "not_found", "Action run not found")
        response = await self._sync(row)
        actions = await self._head_actions(subject.lineage_id)
        response = await self._with_undo(actions, actor, row, response, {})
        [response] = await self._with_retry(actor, caps.act, [row], [response])
        return self._visible(actor, subject.owner_email, response)

    async def _head_actions(self, lineage_id: str) -> dict[str, ActionDefinition]:
        async with self.factory() as db:
            head = await get_deliverable_lineage_head(db, lineage_id)
        if head is None:
            return {}
        await hydrate_deliverable_payload(head, self.store)
        return ACTION_ADAPTER.validate_python((head.rich_payload or {}).get("actions", {}))

    async def _undo_revised(
        self,
        original: DeliverableActionRun,
        head: dict[str, ActionDefinition],
        revisions: dict[str, _Revision],
    ) -> bool:
        """Whether a later revision changed how the run is undone.

        The saved ``outputs.undo`` was written for the inverse and the data sources
        of the run's own revision; another inverse could read the same inputs
        differently, and a repointed source alias would apply them to other data.
        ``revisions`` caches revisions across one listing.
        """
        then = await self._revision(original.deliverable_id, revisions)
        if "head" not in revisions:
            async with self.factory() as db:
                row = await get_deliverable_lineage_head(db, original.lineage_id)
            revisions["head"] = (
                await self._revision(row.deliverable_id, revisions) if row else ({}, {})
            )
        now = (head, revisions["head"][1])

        def binding(
            revision: _Revision,
        ) -> tuple[ActionUndo, ActionDefinition | None, Any] | None:
            actions, sources = revision
            source = actions.get(original.action)
            if source is None or source.undo is None:
                return None
            return source.undo, actions.get(source.undo.run), sources

        return binding(then) != binding(now)

    async def _revision(self, deliverable_id: str, revisions: dict[str, _Revision]) -> _Revision:
        """One revision's actions and data sources, cached in ``revisions``."""
        if deliverable_id not in revisions:
            async with self.factory() as db:
                row = await get_deliverable(db, deliverable_id)
            payload: dict[str, Any] = {}
            if row is not None:
                await hydrate_deliverable_payload(row, self.store)
                payload = row.rich_payload or {}
            revisions[deliverable_id] = (
                ACTION_ADAPTER.validate_python(payload.get("actions", {})),
                payload.get("data_sources", {}),
            )
        return revisions[deliverable_id]

    async def _retry_request(
        self,
        actor: Actor,
        head: DeliverableRow,
        action_name: str,
        request: ActionRunRequest,
        *,
        unchanged: bool,
    ) -> tuple[DeliverableActionRun, ActionRunRequest]:
        """Resolve a retry: the caller's own failed run and, when unchanged, what they entered."""
        assert request.retry_of is not None
        async with self.factory() as db:
            failed = await db.get(DeliverableActionRun, request.retry_of)
        if (
            failed is None
            or failed.lineage_id != head.lineage_id
            or failed.action != action_name
            or failed.triggered_by != action_identity(actor)
        ):
            raise FeedbackError(404, "not_found", "Action run not found")
        synced = await self._sync(failed)
        if (
            synced.status not in {"failed", "cancelled"}
            or failed.undo_of is not None
            or request.undo_of is not None
        ):
            raise FeedbackError(409, "not_a_failure", _NOT_A_FAILURE)
        if not request.confirm_repeat:
            reason = await self._repeat_reason(head, failed)
            if reason is not None:
                raise FeedbackError(409, "repeat_unconfirmed", reason)
        if not unchanged:
            return failed, request
        return failed, request.model_copy(
            update={
                "inputs": _entered(failed.inputs),
                "params": dict(failed.params or {}),
                "item_label": failed.item_label,
            }
        )

    async def _repeat_reason(
        self, head: DeliverableRow, failed: DeliverableActionRun
    ) -> str | None:
        """Why running a failed run's data again needs the person's word, if it does."""
        await hydrate_deliverable_payload(head, self.store)
        payload = head.rich_payload or {}
        async with self.factory() as db:
            later = await db.scalars(
                select(DeliverableActionRun).where(
                    DeliverableActionRun.lineage_id == failed.lineage_id,
                    DeliverableActionRun.action == failed.action,
                    DeliverableActionRun.triggered_by == failed.triggered_by,
                    DeliverableActionRun.created_at > failed.created_at,
                    DeliverableActionRun.status == "completed",
                )
            )
            place = action_work_anchor(payload, failed.action, failed.inputs)
            if any(action_work_anchor(payload, run.action, run.inputs) == place for run in later):
                return "You did this again since, and it went through. Run it with this data too?"
            if failed.submission_id is not None:
                submission = await db.get(FeedbackSubmissionRow, failed.submission_id)
                acted = submission is None or submission.delivery != "rejected"
            elif await db.get(Task, failed.task_id or "") is None:
                acted = True
            else:
                steps = await db.scalars(select(StepRun).where(StepRun.task_id == failed.task_id))
                acted = any(_may_have_acted(step) for step in steps)
        return "Part of this may already have been done. Run it again?" if acted else None

    async def _with_retry(
        self,
        actor: Actor,
        can_act: bool,
        rows: Sequence[DeliverableActionRun],
        responses: Sequence[ActionRunResponse],
    ) -> Sequence[ActionRunResponse]:
        """Say which unsuccessful runs this caller may try again, and which already were."""
        retries = {
            row.run_id: _retry_id(row)
            for row, response in zip(rows, responses, strict=True)
            if response.status in {"failed", "cancelled"}
        }
        async with self.factory() as db:
            started = (
                set(
                    await db.scalars(
                        select(DeliverableActionRun.run_id).where(
                            DeliverableActionRun.run_id.in_(retries.values())
                        )
                    )
                )
                if retries
                else set()
            )
        result = []
        for row, response in zip(rows, responses, strict=True):
            retry = retries.get(row.run_id)
            result.append(
                response
                if retry is None
                else response.model_copy(
                    update={
                        "retried_by": retry if retry in started else None,
                        "can_retry": can_act
                        and retry not in started
                        and row.undo_of is None
                        and row.triggered_by == action_identity(actor),
                    }
                )
            )
        return result

    async def _undo_request(
        self,
        actor: Actor,
        lineage_id: str,
        action_name: str,
        request: ActionRunRequest,
    ) -> tuple[tuple[DeliverableActionRun, ActionUndo], ActionRunRequest]:
        """Resolve an undo: the caller's own completed run and the inputs it returned."""
        assert request.undo_of is not None
        async with self.factory() as db:
            original = await db.get(DeliverableActionRun, request.undo_of)
        if (
            original is None
            or original.lineage_id != lineage_id
            or original.triggered_by != action_identity(actor)
        ):
            raise FeedbackError(404, "not_found", "Action run not found")
        head = await self._head_actions(lineage_id)
        source = head.get(original.action)
        undo = source.undo if source is not None else None
        if undo is None or undo.run != action_name:
            raise FeedbackError(409, "undo_unavailable", "This action cannot be undone.")
        if await self._undo_revised(original, head, {}):
            raise FeedbackError(409, "undo_unavailable", _UNDO_REFUSALS["revised"])
        synced = await self._sync(original)
        async with self.factory() as db:
            inputs = await self._undo_inputs(db, original)
        if synced.status != "completed" or inputs is None:
            raise FeedbackError(409, "undo_unavailable", _UNDO_REFUSALS["no_result"])
        # The inverse gets exactly what the completed workflow returned and the params the
        # original ran with (they may scope the item), never caller values.
        return (original, undo), request.model_copy(
            update={
                "inputs": inputs,
                "params": dict(original.params or {}),
                "item_label": original.item_label,
            }
        )

    @staticmethod
    async def _undo_inputs(db: AsyncSession, row: DeliverableActionRun) -> dict[str, Any] | None:
        """The inverse inputs a completed workflow returned as ``outputs.undo``."""
        task = await db.get(Task, row.task_id) if row.task_id else None
        if task is None or task.status != "completed":
            return None
        state = WorkflowState.model_validate(task.workflow_state or {})
        steps = (state.effective_workflow_definition or {}).get("steps", [])
        for step in reversed(steps):
            output = state.step_outputs.get(step.get("name"))
            undo = ((output or {}).get("outputs") or {}).get("undo")
            if isinstance(undo, dict) and undo:
                return undo
        return None

    @staticmethod
    async def _undo_blocked(
        db: AsyncSession, original: DeliverableActionRun, undo: ActionUndo
    ) -> Literal["undone", "changed"] | None:
        """Why the run can no longer be undone: reverted already, or its item changed."""
        live = DeliverableActionRun.status.not_in(["failed", "cancelled"])
        reverted = await db.scalar(
            select(DeliverableActionRun.run_id)
            .where(DeliverableActionRun.undo_of == original.run_id, live)
            .limit(1)
        )
        if reverted is not None:
            return "undone"
        later = (
            await db.scalars(
                select(DeliverableActionRun).where(
                    DeliverableActionRun.lineage_id == original.lineage_id,
                    DeliverableActionRun.created_at > original.created_at,
                    DeliverableActionRun.run_id != original.run_id,
                    live,
                )
            )
        ).all()
        if undo.item_input is None:
            return "changed" if later else None
        item = (original.inputs or {}).get(undo.item_input)
        if any((run.inputs or {}).get(undo.item_input) == item for run in later):
            return "changed"
        return None

    async def _with_undo(
        self,
        actions: dict[str, ActionDefinition],
        actor: Actor,
        row: DeliverableActionRun,
        response: ActionRunResponse,
        revisions: dict[str, _Revision],
    ) -> ActionRunResponse:
        definition = actions.get(response.action)
        undo = definition.undo if definition is not None else None
        if undo is None or response.status != "completed":
            return response
        revised = await self._undo_revised(row, actions, revisions)
        async with self.factory() as db:
            current = await db.get(DeliverableActionRun, row.run_id)
            assert current is not None
            reason = await self._undo_reason(db, actor, current, undo, revised)
        return response.model_copy(
            update={"undo": ActionRunUndo(run=undo.run, available=reason is None, reason=reason)}
        )

    async def _undo_reason(
        self,
        db: AsyncSession,
        actor: Actor,
        current: DeliverableActionRun,
        undo: ActionUndo,
        revised: bool,
    ) -> Literal["undone", "changed", "no_result", "other", "revised"] | None:
        reason: Literal["undone", "changed", "no_result", "other", "revised"] | None
        if current.triggered_by != action_identity(actor):
            reason = "other"
        elif revised:
            reason = "revised"
        else:
            reason = await self._undo_blocked(db, current, undo)
            if reason is None and await self._undo_inputs(db, current) is None:
                reason = "no_result"
        return reason

    @staticmethod
    def _visible(actor: Actor, owner: str, run: ActionRunResponse) -> ActionRunResponse:
        # Action conversations are private to the document owner; other callers keep
        # their run status and summary without a link they could not open.
        if not actor.is_external and actor.user_email == owner:
            return run
        return run.model_copy(update={"conversation_id": None})

    async def list(
        self,
        actor: Actor,
        subject_id: str,
        *,
        mine: bool = False,
        limit: int | None = None,
        cursor: str | None = None,
        action_names: Sequence[str] = (),
    ) -> ActionRunsResponse:
        """List retained audits without granting access to other owner tasks.

        Without ``limit`` this is the owner's audit panel (100 newest). With it, a
        page of the newest runs, older than ``cursor`` when given; ``mine`` keeps
        only the caller's own runs (their action history) and ``action_names``,
        when given, only runs of those actions.
        """
        subject, head, _, caps = await self.read(actor, subject_id)
        page = min(limit, HISTORY_PAGE_MAX) if limit is not None else 100
        owner = not actor.is_external and actor.user_email == subject.owner_email
        async with self.factory() as db:
            agent = await db.get(Agent, head.owner_agent_id) if head.owner_agent_id else None
            app = await app_owner(db, ("rich_document",), subject.lineage_id) if owner else None
            query = select(DeliverableActionRun).where(
                DeliverableActionRun.lineage_id == subject.lineage_id
            )
            if mine or actor.is_external or actor.user_email != subject.owner_email:
                query = query.where(DeliverableActionRun.triggered_by == action_identity(actor))
            if action_names:
                query = query.where(DeliverableActionRun.action.in_(list(action_names)))
            if cursor is not None:
                after = await db.get(DeliverableActionRun, cursor)
                if after is None or after.lineage_id != subject.lineage_id:
                    raise FeedbackError(422, "invalid_cursor", "The history cursor is invalid")
                query = query.where(
                    (DeliverableActionRun.created_at < after.created_at)
                    | (
                        (DeliverableActionRun.created_at == after.created_at)
                        & (DeliverableActionRun.run_id > after.run_id)
                    )
                )
            rows = (
                await db.scalars(
                    query.order_by(
                        DeliverableActionRun.created_at.desc(), DeliverableActionRun.run_id
                    ).limit(page + 1)
                )
            ).all()
        more = limit is not None and len(rows) > page
        rows = rows[:page]
        actions = await self._head_actions(subject.lineage_id) if limit is not None else {}
        items = []
        revisions: dict[str, _Revision] = {}
        for row in rows:
            response = await self._sync(row)
            if actions:
                response = await self._with_undo(actions, actor, row, response, revisions)
            items.append(self._visible(actor, subject.owner_email, response))
        items = [*await self._with_retry(actor, caps.act, rows, items)]
        return ActionRunsResponse(
            items=items,
            agent_name=(agent.display_name or agent.name) if agent else None,
            can_act=caps.act,
            can_inspect=owner,
            next_cursor=rows[-1].run_id if more else None,
            work_origin=document_work_origin(app, subject.lineage_id) if owner else None,
        )

    async def _sync(self, row: DeliverableActionRun) -> ActionRunResponse:
        receipt = None
        conversation_id = None
        steps: list[ActionStepResponse] = []
        owner_attention = None
        error_source = None
        if row.submission_id:
            async with self.factory() as db:
                submission = await db.get(FeedbackSubmissionRow, row.submission_id)
            if submission is not None:
                conversation_id = submission.destination_conversation_id
                receipt = await self.feedback.submissions.receipt(
                    Actor.user(submission.sender_email), row.submission_id
                )
        # Audit locks cover metadata only; receipt/event-store work stays outside.
        async with self.factory() as db:
            current = await db.scalar(
                select(DeliverableActionRun)
                .where(DeliverableActionRun.run_id == row.run_id)
                .with_for_update()
            )
            assert current is not None
            row = current
            if row.task_id:
                task = await db.get(Task, row.task_id)
                if task is not None:
                    row.status = {"pending": "queued", "ready": "queued"}.get(
                        task.status, task.status
                    )
                    state = WorkflowState.model_validate(task.workflow_state or {})
                    if task.status == "completed":
                        row.outcome_summary = (task.result_summary or "Action completed.")[:2048]
                    owner_attention = state.pending_pause_type
                    recorded = (
                        await db.scalars(
                            select(StepRun)
                            .where(
                                StepRun.task_id == task.task_id,
                                StepRun.attempt_number == task.attempt_number,
                            )
                            .order_by(StepRun.started_at)
                        )
                    ).all()
                    definitions = (state.effective_workflow_definition or {}).get("steps", [])
                    # The error follows the task's current outcome: a retry keeps neither the
                    # last run's refusal nor its conflict.
                    row.error = None
                    if task.status == "failed":
                        refusal = refusal_from_step_runs(state, recorded, task.attempt_number)
                        if refusal is not None:
                            # The document's own check refused the change; its bounded error()
                            # text is what every reader of the run sees.
                            row.error = refusal
                            error_source = "document"
                        elif 0 <= state.current_step_index < len(definitions):
                            failed_name = definitions[state.current_step_index]["name"]
                            failed = next(
                                (
                                    step
                                    for step in reversed(recorded)
                                    if step.step_name == failed_name
                                ),
                                None,
                            )
                            info = (
                                (failed.runtime_info or {})
                                if failed is not None and failed.status == "failed"
                                else {}
                            )
                            head = info.get("revision_conflict_head")
                            if isinstance(head, str) and re.fullmatch(
                                r"(?:art|dlv)_[0-9a-f]{32}", head
                            ):
                                # The document changed under the run: the person refreshes, not retries.
                                row.error = (
                                    f"Source revision conflict. Latest head: {head}. "
                                    "Refresh and run again."
                                )
                                error_source = "revision"
                    statuses = {step.step_name: step.status for step in recorded}
                    steps = [
                        ActionStepResponse(
                            name=step["name"],
                            type=step["type"],
                            status=statuses.get(
                                step["name"],
                                "skipped" if step["name"] in state.skipped_steps else "pending",
                            ),
                        )
                        for step in definitions
                    ]
            elif receipt is not None and row.status not in {"completed", "failed", "cancelled"}:
                row.status = {
                    "complete": "completed",
                    "canceled": "cancelled",
                    "rejected": "failed",
                    "retryable_error": "failed",
                    "irrecoverable_error": "failed",
                }.get(str(receipt.work), str(receipt.work))
                if row.status == "completed":
                    row.outcome_summary = "Action completed."
            if row.status in {"completed", "failed", "cancelled"}:
                row.completed_at = row.completed_at or datetime.now(UTC)
            else:
                row.completed_at = None
            response = ActionRunResponse.model_validate(row, from_attributes=True).model_copy(
                update={
                    "steps": steps,
                    "owner_attention": owner_attention,
                    "conversation_id": conversation_id,
                    "error_source": error_source,
                }
            )
            await db.commit()
        return response

    async def _task_event(self, event: Event) -> None:
        async with self.factory() as db:
            query = select(DeliverableActionRun)
            if event.data.get("task_id"):
                query = query.where(DeliverableActionRun.task_id == event.data["task_id"])
            elif event.data.get("session_id"):
                query = (
                    query.join(
                        FeedbackSubmissionRow,
                        DeliverableActionRun.submission_id == FeedbackSubmissionRow.submission_id,
                    )
                    .join(
                        Session,
                        Session.conversation_id
                        == FeedbackSubmissionRow.destination_conversation_id,
                    )
                    .where(
                        Session.session_id == event.data["session_id"],
                        DeliverableActionRun.status.not_in(["completed", "failed", "cancelled"]),
                    )
                )
            else:
                return
            rows = (await db.scalars(query)).all()
        for row in rows:
            await self._sync(row)
            await self._changed(row.run_id, revision=str(event.timestamp))

    async def _changed(self, run_id: str, *, revision: str | None = None) -> None:
        async with self.factory() as db:
            row = await db.get(DeliverableActionRun, run_id)
        if row is not None:
            watermark = f"{row.run_id}:{revision or row.status}"
            scope = ClusterSignalScope(lineage_id=row.lineage_id)
            await self.bus.publish(
                Event(
                    type=EventType.CLUSTER_SCOPE_INVALIDATED,
                    data={
                        "kind": ClusterSignalKind.ACTION_RUN_CHANGED,
                        "scope": scope.model_dump(exclude_none=True),
                        "revision": watermark,
                    },
                )
            )
            await self.cluster.publish(
                ClusterSignalKind.ACTION_RUN_CHANGED,
                scope=scope,
                revision=watermark,
            )
