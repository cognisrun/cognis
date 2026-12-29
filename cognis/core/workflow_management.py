"""Shared workflow management helpers for API routes and agent tools."""

from __future__ import annotations

import copy
import json
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from cognis.core.management import (
    count_active_task_references_for_workflow,
    validate_workflow_definition,
)
from cognis.core.packages.ownership import ApplyClaim, OwnedByAppError, structure_owner
from cognis.models.workflow import StepDefinition, Workflow, canonical_workflow_digest
from cognis.store.models import WorkflowRow
from cognis.store.queries import (
    create_workflow,
    delete_workflow,
    get_workflow,
    update_workflow,
)

WorkflowFence = Callable[[AsyncSession], Awaitable[None]]
# Workflows app setups create (docs/specs/apps-store.md, B1); nothing else may use it.
PACKAGE_WORKFLOW_PREFIX = "pkg-"


class WorkflowDigestConflict(ValueError):
    """The stored definition is not the one the caller read (``expected_digest``)."""

    def __init__(self, current: str) -> None:
        super().__init__(
            "Workflow changed since it was read; read it again and retry. "
            f"Current definition_digest: {current}"
        )
        self.current = current


async def refuse_app_workflow_binding(
    session: AsyncSession, workflow_id: str, viewer_email: str, *, detach_from: str | None = None
) -> None:
    """Attaching an installed app's workflow to a project, or detaching it, changes where
    it runs: only the app's plan does that. Locks the workflow row first, as adopting a
    workflow does, so the check and an adoption never both commit unseen.

    ``detach_from`` is the project of a detach: one that has no such binding changes
    nothing and learns nothing. The app and setup are named only to a viewer who may
    read the setup.
    """
    import sqlalchemy as sa

    from cognis.core.packages.ownership import may_read_setup
    from cognis.store.models import ProjectWorkflowRow

    await get_workflow(session, workflow_id, for_update=True)
    if detach_from is not None and not await session.scalar(
        sa.select(ProjectWorkflowRow.workflow_id).where(
            ProjectWorkflowRow.project_id == detach_from,
            ProjectWorkflowRow.workflow_id == workflow_id,
        )
    ):
        return
    owner = await structure_owner(session, ("workflow",), workflow_id)
    if owner is not None:
        raise OwnedByAppError(owner, named=await may_read_setup(session, owner, viewer_email))


@dataclass(frozen=True)
class DerivedSync:
    """What an installed app derives in one of its workflows from its data right now: the
    value per field, the data heads read, and the derivations and setup it used
    (``ownership.committed_derivations``)."""

    values: dict[str, Any]
    heads: dict[str, str]
    derivations: dict[str, Any]
    configuration_id: str


async def _derived_sync(
    session_factory: Any, workflow_id: str, owner_email: str
) -> DerivedSync | None:
    """The derived fields of an installed app's workflow computed now, as its apply would
    write them; None for a workflow no app derives anything in. Reads the app's data
    with no transaction open."""
    from cognis.core.packages.config_schema import pointer_get
    from cognis.core.packages.live import LiveReader
    from cognis.core.packages.ownership import app_owner, governing_derivations
    from cognis.core.rich_data import data_service

    async with session_factory() as session:
        owner = await app_owner(session, ("workflow",), workflow_id)
        if owner is None:
            return None
        row = await get_workflow(session, workflow_id)
        live = dict(row.definition or {}) if row is not None else {}
        derivations = await governing_derivations(
            session, owner.configuration_id, workflow_id, live
        )
    if not derivations:
        return None
    reader = LiveReader(session_factory, data_service(session_factory).artifact_store, owner_email)
    values: dict[str, Any] = {}
    heads: dict[str, str] = {}
    for pointer, spec in derivations.items():
        derived = await reader.derive(spec, pointer_get(live, pointer))
        values[pointer] = derived.value
        heads.update(derived.heads)
    return DerivedSync(values, heads, derivations, owner.configuration_id)


async def _hold_derived_sources(session: AsyncSession, sync: DerivedSync) -> bool:
    """Hold the data a derived value was read from, as the app's apply does: until this
    transaction commits no new revision lands. False when one landed since the read."""
    from cognis.store.document_locks import lock_document_lineages
    from cognis.store.models import ArtifactRecordRow
    from cognis.store.queries import get_artifact_lineage_head

    await lock_document_lineages(session, ArtifactRecordRow, sorted(sync.heads), shared=True)
    for lineage, head in sync.heads.items():
        current = await get_artifact_lineage_head(session, lineage)
        if current is None or current.artifact_id != head:
            return False
    return True


async def _derivations_current(
    session: AsyncSession, workflow_id: str, live: dict[str, Any], sync: DerivedSync
) -> bool:
    """Under the workflow's row lock, which the app's apply takes to change it: whether
    the derivations ``sync`` used still govern the locked definition ``live``."""
    from cognis.core.packages.ownership import governing_derivations

    current = await governing_derivations(session, sync.configuration_id, workflow_id, live)
    return _canonical(current) == _canonical(sync.derivations)


def _canonical(value: Any) -> str:
    # Type-sensitive: true and 1 differ, as they do in the stored JSON.
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


async def _refuse_app_workflow(
    session: AsyncSession,
    workflow_id: str,
    apply_claim: ApplyClaim | None,
    change: tuple[dict[str, Any], dict[str, Any]] | None = None,
    sync: DerivedSync | None = None,
) -> bool:
    """An installed app's workflow changes or goes only through its plan and apply.

    ``change`` is an edit's (current, new) definition. It is the app's own state, not a
    structural change, when it differs only in fields the app derives from its data
    and sets them to exactly what the app derives now (``sync``, read from data the
    caller holds unchanged, by derivations checked current): what the app's next apply
    would write there. Returns whether the edit was allowed only as such a sync.
    """
    from cognis.core.packages.config_schema import pointer_get
    from cognis.core.packages.planner import delete_pointer

    owner = await structure_owner(session, ("workflow",), workflow_id, apply_claim)
    if owner is None:
        return False
    if change is not None and sync is not None and sync.values:
        current, new = (validate_workflow_definition(copy.deepcopy(item)) for item in change)
        derived_as_now = all(
            _canonical(pointer_get(new, pointer)) == _canonical(value)
            for pointer, value in sync.values.items()
        )
        for pointer in sync.values:
            delete_pointer(current, pointer)
            delete_pointer(new, pointer)
        if derived_as_now and _canonical(current) == _canonical(new):
            return True
    raise OwnedByAppError(owner)


def workflow_definition_digest(definition: dict[str, Any]) -> str:
    """Digest of a stored definition, as ``WorkflowResponse.definition_digest`` reports it."""
    return canonical_workflow_digest(Workflow.model_validate(definition))


class SkillWorkflowSource(BaseModel):
    """A skill with saved decomposition that can materialize a workflow."""

    skill_id: str
    name: str
    description: str | None = None
    instructions: str
    tags: list[str] = Field(default_factory=list)
    steps: list[dict[str, Any]] = Field(default_factory=list)


def skill_workflow_criteria(source: SkillWorkflowSource) -> str:
    """Describe the intended domain of an explicitly selected skill workflow."""

    tags = [tag for tag in (getattr(source, "tags", None) or []) if isinstance(tag, str)]
    parts = [f"Tasks explicitly matching the skill domain: {source.name}."]
    if source.description:
        parts.append(source.description.strip())
    if tags:
        parts.append("Tags: " + ", ".join(tags))
    parts.append("Do not use for unrelated tasks that only share generic action verbs.")
    return " ".join(part for part in parts if part)


def build_skill_workflow_payload(
    *,
    source: SkillWorkflowSource,
    owner_email: str,
    lifecycle: str,
    composition_source: str,
    composition_intent: str | None = None,
) -> dict[str, Any]:
    """Build a workflow payload from a decomposed skill."""

    return {
        "name": f"{source.name} Workflow",
        "description": source.description or f"Derived from skill {source.name}",
        "criteria": skill_workflow_criteria(source),
        "tags": sorted({*source.tags, "skill"}),
        "interaction": {"mode": "explicit_gates"},
        "defaults": {
            "evaluate": True,
            "max_attempts": 3,
            "on_exhausted": "gate",
            "delivery": {
                "completion_mode_family": "auto",
                "allow_silent_completion": False,
            },
        },
        "steps": source.steps,
        "is_system": False,
        "owner_email": owner_email,
        "lifecycle": lifecycle,
        "archived_at": None,
        "lineage": {
            "base_workflow_id": None,
            "source_skill_ids": [source.skill_id],
            "composition_source": composition_source,
            "composition_intent": composition_intent,
        },
    }


async def get_skill_workflow_source(
    *, session_factory: Any, owner_email: str, skill_id: str
) -> SkillWorkflowSource:
    """Load a decomposed skill visible to the user as a workflow source."""

    from cognis.core.skill_access import list_readable_skills
    from cognis.tools.skill_service import resolve_current_skill_version

    async with session_factory() as session:
        rows = await list_readable_skills(session, actor_email=owner_email, skill_id=skill_id)
        if not rows:
            raise ValueError("Skill not found")
        row = rows[0]
        version_row = await resolve_current_skill_version(session, row)
        instructions = version_row.instructions if version_row is not None else row.instructions
        steps = [
            item
            for item in (
                (getattr(version_row, "steps", None) if version_row is not None else None)
                or (getattr(row, "steps", None) or [])
            )
            if isinstance(item, dict)
        ]
        if not steps:
            raise ValueError("Skill has no saved workflow decomposition")
        return SkillWorkflowSource(
            skill_id=row.skill_id,
            name=row.name,
            description=row.description,
            instructions=instructions,
            tags=[tag for tag in (row.tags or []) if isinstance(tag, str)],
            steps=steps,
        )


async def get_attached_skill_workflow_source(
    *,
    session_factory: Any,
    owner_email: str,
    agent: Any,
    skill_id: str,
    project_id: str | None,
) -> SkillWorkflowSource:
    """Load a decomposed skill only if it is attached to the agent.

    ``owner_email`` is the person the work runs for and ``project_id`` its
    project; both decide which skills that person may use with the agent.
    """

    from cognis.tools.skills import resolve_skills_for_agent

    async with session_factory() as session:
        resolved_skills = await resolve_skills_for_agent(
            session,
            agent,
            owner_email=owner_email,
            project_id=project_id,
        )
    for skill in resolved_skills.skills:
        if skill.skill_id != skill_id:
            continue
        if not skill.attached:
            break
        if not skill.steps:
            raise ValueError("Skill has no saved workflow decomposition")
        return SkillWorkflowSource(
            skill_id=skill.skill_id,
            name=skill.name,
            description=skill.description,
            instructions=skill.instructions,
            tags=[tag for tag in (getattr(skill, "tags", None) or []) if isinstance(tag, str)],
            steps=skill.steps,
        )
    raise ValueError("Skill is not attached to the selected agent")


async def materialize_skill_workflow(
    *,
    session_factory: Any,
    owner_email: str,
    skill_id: str,
    lifecycle: str,
    composition_source: str,
    composition_intent: str | None = None,
    source: SkillWorkflowSource | None = None,
) -> Any:
    """Create a concrete workflow from a skill's saved decomposition."""

    source = source or await get_skill_workflow_source(
        session_factory=session_factory,
        owner_email=owner_email,
        skill_id=skill_id,
    )
    payload = build_skill_workflow_payload(
        source=source,
        owner_email=owner_email,
        lifecycle=lifecycle,
        composition_source=composition_source,
        composition_intent=composition_intent,
    )
    return await create_user_workflow(
        session_factory=session_factory,
        owner_email=owner_email,
        payload=payload,
        allow_ephemeral=lifecycle == "ephemeral",
    )


async def delete_materialized_workflow(*, session_factory: Any, workflow_id: str) -> None:
    """Delete a just-created workflow after downstream failures."""

    async with session_factory() as session:
        await delete_workflow(session, workflow_id)
        await session.commit()


async def list_workflows_for_user(
    *,
    workflow_registry: Any,
    owner_email: str,
    include_ephemeral: bool = False,
) -> list[Any]:
    """List workflows visible to the user."""

    return list(
        await workflow_registry.list_for_management(
            owner_email=owner_email,
            include_disabled=True,
            include_ephemeral=include_ephemeral,
        )
    )


async def get_workflow_for_user(
    *, workflow_registry: Any, workflow_id: str, owner_email: str, project_id: str | None = None
) -> Any | None:
    """Return a visible workflow for the user."""

    workflow = await workflow_registry.get(
        workflow_id, owner_email=owner_email, include_disabled=True, project_id=project_id
    )
    if workflow is None:
        return None
    if workflow.is_system or workflow.owner_email in {owner_email, None}:
        return workflow
    return None


async def get_workflow_for_management(
    *, workflow_registry: Any, workflow_id: str, owner_email: str
) -> Any | None:
    """Read a definition administratively without granting execution eligibility."""
    workflow = await workflow_registry.get_for_management(
        workflow_id, owner_email=owner_email, include_disabled=True
    )
    if workflow is not None and (workflow.is_system or workflow.owner_email in {owner_email, None}):
        return workflow
    return None


async def create_user_workflow(
    *,
    session_factory: Any,
    owner_email: str,
    payload: dict[str, Any],
    allow_ephemeral: bool = False,
    fence: WorkflowFence | None = None,
    package_workflow: bool = False,
) -> Any:
    """Create a user-owned workflow after validation.

    ``fence(session)`` runs in the creating transaction right after the insert, so it
    can read the new row, and may raise to abort the creation. IDs starting with
    ``pkg-`` are reserved for the workflows app setups create (``package_workflow``),
    so such an ID always names one an app made.
    """

    workflow_id = payload.get("workflow_id") or f"wf_{uuid.uuid4().hex[:12]}"
    if str(workflow_id).startswith(PACKAGE_WORKFLOW_PREFIX) and not package_workflow:
        raise ValueError("Workflow IDs starting with pkg- are reserved for apps")
    definition = {
        "workflow_id": workflow_id,
        "name": payload["name"],
        "description": payload.get("description", ""),
        "version": payload.get("version", 1),
        "criteria": payload.get("criteria", ""),
        "tags": payload.get("tags", []),
        "interaction": payload.get("interaction", {}),
        "defaults": payload.get("defaults", {}),
        "steps": payload["steps"],
        "is_system": False,
        "owner_email": owner_email,
        "lifecycle": payload.get("lifecycle", "persistent"),
        "lineage": payload.get("lineage"),
    }
    if payload.get("presentation") is not None:
        definition["presentation"] = payload["presentation"]
    if payload.get("work") is not None:
        definition["work"] = payload["work"]
    if definition["lifecycle"] == "ephemeral" and not allow_ephemeral:
        raise ValueError("Ephemeral lifecycle is reserved for composed workflows")
    definition = validate_workflow_definition(definition)

    async with session_factory() as session:
        row = await create_workflow(
            session,
            workflow_id=workflow_id,
            name=definition["name"],
            description=str(definition.get("description", "")),
            definition=definition,
            version=int(definition.get("version", 1)),
            is_system=False,
            owner_email=owner_email,
            lifecycle=str(definition.get("lifecycle", "persistent")),
        )
        if fence is not None:
            await fence(session)
        await session.commit()
        await session.refresh(row)
        return row


async def update_user_workflow(
    *,
    session_factory: Any,
    workflow_id: str,
    owner_email: str,
    payload: dict[str, Any],
    allow_ephemeral: bool = False,
    editing_agent_id: str | None = None,
    editor_origin: str | None = None,
    expected_digest: str | None = None,
    fence: WorkflowFence | None = None,
    apply_claim: ApplyClaim | None = None,
) -> Any:
    """Update a user-owned workflow after validation and active-run checks.

    An agent edit (``editing_agent_id``) re-derives the origin of every task
    and schedule that references the workflow: ``editor_origin`` of
    ``owner_delegated`` keeps granting dependents granting and names the agent,
    anything else demotes them to ``agent_composed``.

    ``expected_digest`` is a compare-and-set on the stored definition, checked
    under the row lock: a different digest raises :class:`WorkflowDigestConflict`
    and writes nothing. ``fence(session)`` runs in the same transaction. An installed
    app's workflow changes only with that app's ``apply_claim`` (``OwnedByAppError``
    otherwise).
    """

    async with session_factory() as session:
        row = await get_workflow(session, workflow_id)
        if row is None:
            raise ValueError("Workflow not found")
        if row.is_system:
            raise ValueError("System workflows are read-only")
        if getattr(row, "lifecycle", "persistent") == "ephemeral":
            raise ValueError("Ephemeral workflows are read-only; promote or duplicate them first")
        if row.owner_email != owner_email:
            raise ValueError("Workflow access denied")

    if await count_active_task_references_for_workflow(session_factory, workflow_id) > 0:
        raise ValueError("Cannot modify a workflow referenced by active tasks")

    sync = None
    if apply_claim is None:
        from cognis.core.evaluation_runtime import EvaluationError
        from cognis.core.packages.live import PackageFailure

        try:
            sync = await _derived_sync(session_factory, workflow_id, owner_email)
        except (PackageFailure, EvaluationError):
            # Unreadable app data confirms nothing: the edit is judged without it.
            sync = None

    async with session_factory() as session:
        if fence is not None:
            await fence(session)
        # The data derived values were read from first, as the app's apply holds it.
        moved = sync is not None and not await _hold_derived_sources(session, sync)
        # Write-locked before it is read, so concurrent edits cannot both build on
        # the same definition and lose one: a no-op write takes the row lock on
        # PostgreSQL and the database write lock on SQLite, which ignores FOR UPDATE.
        await session.execute(
            sa.update(WorkflowRow)
            .where(WorkflowRow.workflow_id == workflow_id)
            .values(workflow_id=WorkflowRow.workflow_id)
            .execution_options(synchronize_session=False)
        )
        row = await get_workflow(session, workflow_id, for_update=True)
        assert row is not None
        if moved or (
            sync is not None
            and not await _derivations_current(
                session, workflow_id, dict(row.definition or {}), sync
            )
        ):
            # The app's data or the app changed since its derived values were read, or
            # the app is being changed now: read again.
            raise WorkflowDigestConflict(workflow_definition_digest(dict(row.definition or {})))
        if expected_digest is not None:
            current = workflow_definition_digest(dict(row.definition or {}))
            if current != expected_digest:
                raise WorkflowDigestConflict(current)
        definition = dict(row.definition or {})
        step_patches = payload.get("step_patches")
        payload = {key: value for key, value in payload.items() if key != "step_patches"}
        if step_patches:
            if payload.get("steps") is not None:
                raise ValueError("Send either steps or step_patches, not both")
            payload["steps"] = apply_step_patches(list(definition.get("steps") or []), step_patches)
        definition.update({key: value for key, value in payload.items() if value is not None})
        for field in ("presentation", "work"):
            if field in payload and payload[field] is None:
                definition.pop(field, None)
        definition["workflow_id"] = workflow_id
        definition["is_system"] = False
        definition["owner_email"] = owner_email
        if definition.get("lifecycle") == "ephemeral" and not allow_ephemeral:
            raise ValueError("Ephemeral lifecycle is reserved for composed workflows")
        definition = validate_workflow_definition(definition)
        # The edit as it will be stored, compared under the row lock adoption takes too.
        synced = await _refuse_app_workflow(
            session, workflow_id, apply_claim, (dict(row.definition or {}), definition), sync
        )
        if synced and _canonical(validate_workflow_definition(dict(row.definition or {}))) == (
            _canonical(definition)
        ):
            # Already as the app derives it: nothing to write, no authorship to record.
            # Detached as loaded, so the caller can still read it.
            session.expunge(row)
            await session.rollback()
            return row
        ok = await update_workflow(
            session,
            workflow_id,
            updates={
                **({"name": payload["name"]} if payload.get("name") is not None else {}),
                **(
                    {"description": payload["description"]}
                    if payload.get("description") is not None
                    else {}
                ),
                **({"version": payload["version"]} if payload.get("version") is not None else {}),
                **(
                    {"lifecycle": payload["lifecycle"]}
                    if payload.get("lifecycle") is not None
                    else {}
                ),
                "definition": definition,
            },
        )
        if not ok:
            raise ValueError("Workflow update failed")
        from sqlalchemy import update

        from cognis.core.workflow_step_scope import (
            AGENT_COMPOSED,
            GRANTING_ORIGINS,
            OWNER_DELEGATED,
        )
        from cognis.store.models import Schedule, Task

        # Re-derivation and replacement commit together. A saved owner schedule
        # does not approve a replacement definition by an agent that does not act
        # for the owner; one that does is recorded as its author, and an owner
        # edit clears an earlier agent's authorship of the replaced definition.
        for model in (Schedule, Task):
            statement = update(model).where(model.workflow_id == workflow_id)
            if editing_agent_id is None:
                statement = statement.where(model.configured_by_agent_id.is_not(None))
            elif editor_origin == OWNER_DELEGATED:
                statement = statement.where(
                    model.creation_origin.in_(sorted(GRANTING_ORIGINS))
                ).values(creation_origin=OWNER_DELEGATED)
            else:
                statement = statement.values(creation_origin=AGENT_COMPOSED)
            await session.execute(statement.values(configured_by_agent_id=editing_agent_id))
        await session.commit()
        await session.refresh(row)
        return row


_STEP_CONFIG_FIELDS = ("tool_call", "program", "condition", "complete", "wait", "stage", "on_skip")
_STEP_FIELDS = frozenset(field.alias or name for name, field in StepDefinition.model_fields.items())


def _without_none(values: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in values.items() if value is not None}


def _step_without_unset_fields(step: Any) -> Any:
    if not isinstance(step, dict):
        return step
    cleaned = _without_none(step)
    for field in _STEP_CONFIG_FIELDS:
        config = cleaned.get(field)
        if isinstance(config, dict):
            config = _without_none(config)
            if field == "program" and isinstance(config.get("limits"), dict):
                config["limits"] = _without_none(config["limits"])
            cleaned[field] = config
    return cleaned


def workflow_arguments_without_unset(arguments: dict[str, Any]) -> dict[str, Any]:
    """Treat null as unset in workflow authoring arguments.

    ``get_workflow`` returns every model field, including ``null`` for unset
    optionals; dropping them lets that output be sent back unchanged. Only
    workflow structure is cleaned: free-form values such as tool args, outputs
    and program schemas keep their nulls.
    """

    cleaned = _without_none(arguments)
    if "presentation" in arguments and arguments["presentation"] is None:
        # An explicit null presentation removes the phase grouping.
        cleaned["presentation"] = None
    if isinstance(cleaned.get("steps"), list):
        cleaned["steps"] = [_step_without_unset_fields(step) for step in cleaned["steps"]]
    presentation = cleaned.get("presentation")
    if isinstance(presentation, dict) and isinstance(presentation.get("phases"), list):
        cleaned["presentation"] = {
            **presentation,
            "phases": [
                _without_none(phase) if isinstance(phase, dict) else phase
                for phase in presentation["phases"]
            ],
        }
    return cleaned


def apply_step_patches(steps: list[Any], patches: list[dict[str, Any]]) -> list[Any]:
    """Return ``steps`` with each patch's ``set`` fields applied to its named step.

    A ``null`` value removes the field, so the step falls back to its default.
    """

    patched = [dict(step) if isinstance(step, dict) else step for step in steps]
    by_name = {
        step.get("name"): index for index, step in enumerate(patched) if isinstance(step, dict)
    }
    for patch in patches:
        name = patch.get("name")
        if name not in by_name:
            raise ValueError(f"step_patches references unknown step: {name!r}")
        changes = patch.get("set") or {}
        if "name" in changes and changes["name"] != name:
            raise ValueError("step_patches cannot rename a step; send steps instead")
        unknown = sorted(set(changes) - _STEP_FIELDS)
        if unknown:
            raise ValueError(f"step_patches sets unknown step fields: {', '.join(unknown)}")
        step = patched[by_name[name]]
        for key, value in changes.items():
            if value is None:
                step.pop(key, None)
            else:
                step[key] = value
    return patched


async def delete_user_workflow(
    *,
    session_factory: Any,
    workflow_id: str,
    owner_email: str,
    fence: WorkflowFence | None = None,
    apply_claim: ApplyClaim | None = None,
) -> bool:
    """Delete a user-owned workflow if it is safe to do so.

    ``fence(session)`` runs in the deleting transaction and may raise to keep it. An
    installed app's workflow goes only with that app's ``apply_claim``.
    """

    async with session_factory() as session:
        row = await get_workflow(session, workflow_id)
        if row is None:
            raise ValueError("Workflow not found")
        if row.is_system:
            raise ValueError("System workflows are read-only")
        if getattr(row, "lifecycle", "persistent") == "ephemeral":
            raise ValueError("Ephemeral workflows are read-only; promote or duplicate them first")
        if row.owner_email != owner_email:
            raise ValueError("Workflow access denied")
        await _refuse_app_workflow(session, workflow_id, apply_claim)

    if await count_active_task_references_for_workflow(session_factory, workflow_id) > 0:
        raise ValueError("Cannot delete a workflow referenced by active tasks")

    async with session_factory() as session:
        if fence is not None:
            await fence(session)
        # The row lock orders this delete against adoption, which locks it too.
        await get_workflow(session, workflow_id, for_update=True)
        await _refuse_app_workflow(session, workflow_id, apply_claim)
        ok = await delete_workflow(session, workflow_id)
        await session.commit()
        return ok


async def duplicate_visible_workflow(
    *,
    session_factory: Any,
    workflow_registry: Any,
    workflow_id: str,
    owner_email: str,
    allow_admin: bool = False,
) -> Any:
    """Duplicate a visible workflow into a new user-owned workflow."""

    workflow = await get_workflow_for_user(
        workflow_registry=workflow_registry,
        workflow_id=workflow_id,
        owner_email=owner_email,
    )
    if workflow is None and allow_admin:
        workflow = await workflow_registry.get(
            workflow_id, owner_email=owner_email, include_disabled=True
        )
    if workflow is None:
        raise ValueError("Workflow not found")

    new_workflow_id = f"wf_{uuid.uuid4().hex[:12]}"
    definition = workflow.model_dump(mode="json", exclude_none=True)
    definition["workflow_id"] = new_workflow_id
    definition["name"] = f"{workflow.name} Copy"
    definition["is_system"] = False
    definition["owner_email"] = owner_email
    definition["lifecycle"] = "persistent"
    definition["archived_at"] = None
    definition = validate_workflow_definition(definition)

    async with session_factory() as session:
        row = await create_workflow(
            session,
            workflow_id=new_workflow_id,
            name=definition["name"],
            description=str(definition.get("description", "")),
            definition=definition,
            version=int(definition.get("version", 1)),
            is_system=False,
            owner_email=owner_email,
            lifecycle="persistent",
        )
        await session.commit()
        await session.refresh(row)
        return row
