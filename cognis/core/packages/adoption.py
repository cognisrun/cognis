"""Personal packages that adopt existing objects in place (an app made from a document).

The rule (docs/specs/packages.md, "Personal apps by adoption"): an app is always a
package setup. A personal package may adopt existing documents, data files, workflows
and schedules, but only

- an owner-only ``local.*`` instance release that its owner (or the owner's own agent)
  published: every release of the package private and no audience but the owner's own;
- only the owner's own objects, in the setup's project or in none, and none another
  live setup holds;
- only as the plan the owner reviews lists them.

Adopting changes nothing in the object: no ownership, grant or label change, nothing
copied, created or deleted. The setup's ledger records it (marked :data:`IN_PLACE`) and
removing the setup lets it go. The planner checks the rules when it plans, the apply
claim checks the release rules again under the package fence, and each object is
checked again under its own lock in the transaction that records it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa

from cognis.store.models import (
    Agent,
    ArtifactRecordRow,
    DeliverableRow,
    PackageAudienceRow,
    PackageConfigurationRow,
    PackageLedgerRow,
    PackagePublisherRow,
    PackageVersionRow,
    ProjectWorkflowRow,
    Schedule,
)

# The ledger detail and operation detail of an adopted object.
IN_PLACE = "in_place"
# What people call each kind of adopted object when it has no name of its own.
KIND_NAMES = {
    "rich_document": "Document",
    "data_artifact": "Data file",
    "workflow": "Workflow",
    "schedule": "Schedule",
}


def in_place(detail: Any) -> bool:
    """Whether a ledger entry's detail marks an object the setup adopted in place."""
    return isinstance(detail, dict) and detail.get(IN_PLACE) is True


def adopted_write(op: dict[str, Any]) -> bool:
    """Whether an operation writes an adopted document from the app's template.

    The document is the owner's own and the release is owner-only, so the scope rules of
    published apps (what a document may name, which file labels it uses) do not judge
    it: it names what its owner wrote in it. Publishing it still checks media, data
    sources and actions as the owner's own publication. The applier proves from the
    setup's ledger that the target is a document the setup adopted.
    """
    return (
        op.get("kind") == "rich_document"
        and op.get("action") == "update"
        and (op.get("payload") or {}).get("in_place") is True
    )


def adopts_in_place(operations: list[dict[str, Any]]) -> bool:
    """Whether a plan adopts objects in place, keeps ones it adopted, or writes an adopted
    document from its template: the release rules (``adoption_refusal``) apply to it."""
    return any(
        op.get("detail") == IN_PLACE and op.get("action") in {"adopt", "noop"} or adopted_write(op)
        for op in operations
    )


class NotAdoptable(Exception):
    """The object may not be adopted now; ``message`` is safe to show its owner."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class AdoptedObject:
    """A live object of the owner: its stable ID (a lineage for documents and files),
    what people call it, and the projects it belongs to (a workflow can be bound to
    several, anything else to one or none)."""

    kind: str
    id: str
    title: str
    projects: frozenset[str]


# Why a release may not adopt, in the words its owner reads.
REFUSALS = {
    "not_personal": (
        "Only your own personal apps can adopt documents, data, workflows and schedules "
        "you already have."
    ),
    "not_owner_only": (
        "This app is shared beyond you, so it can't adopt your existing documents, data "
        "or schedules. Keep it private and get it only for yourself."
    ),
    "agent_not_owners": "Only your own agents can make an app from your documents.",
}


async def adoption_refusal(
    db: Any,
    *,
    owner: str,
    package_id: str,
    version: str,
    audience_id: str | None,
    agent_id: str | None,
) -> str | None:
    """Why ``owner`` may not adopt with this release now (a :data:`REFUSALS` key), or None.

    Allowed only for an instance release the owner published under their own ``local.``
    publisher, while every release of the package is private and the owner's own got
    record (``audience_id``, the plan's) is the package's only live audience, and only
    by the owner in person or through one of the owner's own agents.
    """
    release: PackageVersionRow | None = await db.get(PackageVersionRow, (package_id, version))
    publisher = await db.scalar(
        sa.select(PackagePublisherRow.publisher_id).where(PackagePublisherRow.user_email == owner)
    )
    manifest = release.manifest if release is not None else None
    if (
        release is None
        or release.source != "instance"
        or release.published_by != owner
        or publisher is None
        or not str(publisher).startswith("local.")
        or not isinstance(manifest, dict)
        or manifest.get("publisher") != publisher
        or not package_id.startswith(f"{publisher}.")
    ):
        return "not_personal"
    shared = await db.scalar(
        sa.select(sa.func.count()).where(
            PackageVersionRow.package_id == package_id,
            PackageVersionRow.withdrawn_at.is_(None),
            sa.or_(
                PackageVersionRow.visibility != "private",
                PackageVersionRow.published_by.is_distinct_from(owner),
            ),
        )
    )
    audiences = list(
        await db.execute(
            sa.select(
                PackageAudienceRow.audience_id,
                PackageAudienceRow.audience_type,
                PackageAudienceRow.audience_ref,
            ).where(
                PackageAudienceRow.package_id == package_id,
                PackageAudienceRow.removed_at.is_(None),
            )
        )
    )
    if (
        shared
        or release.withdrawn_at is not None
        or [tuple(row) for row in audiences] != [(audience_id, "user", owner)]
    ):
        return "not_owner_only"
    if agent_id is not None:
        agent = await db.get(Agent, agent_id)
        if agent is None or agent.owner_email != owner:
            return "agent_not_owners"
    return None


def _not_found(kind: str) -> NotAdoptable:
    return NotAdoptable(
        "not_found",
        f"{KIND_NAMES[kind]} not found among your own. An app adopts only what you own.",
    )


async def owned_object(db: Any, owner: str, kind: str, ref: str, *, lock: bool) -> AdoptedObject:
    """The owner's own live object ``ref`` names, by any revision of a document or file.

    Shared access is not ownership. ``lock`` holds it until the caller's transaction
    ends: a document or file lineage exclusively, a workflow or schedule row for update.
    Raises :class:`NotAdoptable` (``not_found``, ``gone``).
    """
    from cognis.store.document_locks import lock_document_lineages
    from cognis.store.queries import (
        get_artifact_lineage_head,
        get_deliverable_lineage_head,
        get_workflow,
    )

    if kind == "rich_document":
        row = await db.get(DeliverableRow, ref)
        if row is None or row.owner_email != owner:
            raise _not_found(kind)
        lineage = row.lineage_id or row.deliverable_id
        if lock:
            await lock_document_lineages(db, DeliverableRow, [lineage])
        head = await get_deliverable_lineage_head(db, lineage)
        if head is None:
            raise NotAdoptable("gone", "The document is in Trash. Restore it first.")
        if head.owner_email != owner:
            raise _not_found(kind)
        return AdoptedObject(
            kind, lineage, head.title or KIND_NAMES[kind], _projects(head.project_id)
        )
    if kind == "data_artifact":
        record = await db.get(ArtifactRecordRow, ref)
        if record is None or record.owner_email != owner:
            raise _not_found(kind)
        lineage = record.lineage_id or record.artifact_id
        if lock:
            await lock_document_lineages(db, ArtifactRecordRow, [lineage])
        current = await get_artifact_lineage_head(db, lineage)
        if current is None:
            raise NotAdoptable("gone", "The data file is in Trash. Restore it first.")
        if current.owner_email != owner:
            raise _not_found(kind)
        return AdoptedObject(kind, lineage, current.filename, _projects(current.project_id))
    if kind == "workflow":
        workflow = await get_workflow(db, ref, for_update=lock)
        if workflow is None or workflow.is_system or workflow.owner_email != owner:
            raise _not_found(kind)
        bound = await db.scalars(
            sa.select(ProjectWorkflowRow.project_id).where(ProjectWorkflowRow.workflow_id == ref)
        )
        return AdoptedObject(kind, workflow.workflow_id, workflow.name, frozenset(bound))
    if kind == "schedule":
        query = sa.select(Schedule).where(Schedule.schedule_id == ref)
        schedule = await db.scalar(query.with_for_update() if lock else query)
        if schedule is None or schedule.created_by != owner:
            raise _not_found(kind)
        return AdoptedObject(
            kind, schedule.schedule_id, schedule.name, _projects(schedule.project_id)
        )
    raise NotAdoptable("not_found", "An app can't adopt this kind of item.")


def _projects(project_id: str | None) -> frozenset[str]:
    return frozenset({project_id}) if project_id else frozenset()


STEP_DRAFT_OPEN = (
    "A task is still writing this document. Make it an app when the task has finished."
)


async def step_draft_open(db: Any, lineage: str) -> bool:
    """Whether a task step still has an unfinished output in a document's lineage.

    Such a draft is replaced by the step's next write without a revision check (it
    inherits the lineage), so a document with one is not adopted: the app would not be
    its only writer. Under the lineage lock a step takes for its writes too.
    """
    from cognis.store.content_liveness import deliverable_in_lineage

    return (
        await db.scalar(
            sa.select(DeliverableRow.deliverable_id)
            .where(
                deliverable_in_lineage(lineage),
                DeliverableRow.step_run_id.is_not(None),
                DeliverableRow.status == "buffered",
            )
            .limit(1)
        )
        is not None
    )


async def adoptable(
    db: Any,
    owner: str,
    kind: str,
    ref: str,
    *,
    project_id: str | None,
    configuration_id: str,
    lock: bool = False,
) -> AdoptedObject:
    """The live object ``ref`` names, when ``owner`` may adopt it into a setup now.

    The object must be the owner's own and live (:func:`owned_object`, which ``lock``
    passes on: two setups adopting the same object then serialize), in ``project_id``
    or in no project, and held by no other live setup. Raises :class:`NotAdoptable`.
    """
    found = await owned_object(db, owner, kind, ref, lock=lock)
    if kind == "rich_document" and await step_draft_open(db, found.id):
        raise NotAdoptable("in_progress", STEP_DRAFT_OPEN)
    if any(item != project_id for item in found.projects):
        raise NotAdoptable(
            "other_project", f"{found.title} belongs to another project, so it stays out."
        )
    held = await db.scalar(
        sa.select(PackageConfigurationRow.title)
        .join(
            PackageLedgerRow,
            PackageLedgerRow.configuration_id == PackageConfigurationRow.configuration_id,
        )
        .where(
            PackageLedgerRow.resource_id == found.id,
            PackageLedgerRow.configuration_id != configuration_id,
            PackageConfigurationRow.status != "removed",
        )
        .limit(1)
    )
    if held is not None:
        raise NotAdoptable("other_app", f"{found.title} is already part of another app.")
    return found


async def adopted_title(db: Any, owner: str, kind: str, ref: str) -> str:
    """What the owner calls an object their setup adopted, or its kind when it is gone."""
    try:
        return (await owned_object(db, owner, kind, ref, lock=False)).title
    except NotAdoptable:
        return KIND_NAMES.get(kind, "Item")
