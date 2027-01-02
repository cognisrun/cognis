"""What an installed app owns, and the one writer that may change its structure.

While a package setup is installed (any status but ``removed``), the documents, data
files, workflows and schedules its ledger records belong to the app, created by it or
adopted in place:

- Trash refuses them: ``content_dependencies`` counts the setup as a use of its
  documents, data files and pictures.
- Their structure changes only through plan and apply: a new revision of an app
  document, a schema statement (CREATE, ALTER, DROP) on an app's data through
  ``data_sql``, a new file revision of an app's DuckDB data, and any change of an app's
  workflow or schedule except turning the schedule on or off. Data writes (rows,
  document actions, a JSON data file's next revision) stay allowed.

The package applier is the one writer of that structure. It proves itself with the
claim of the plan it applies (:class:`ApplyClaim`), checked in the writing transaction
against the plan row and the setup's ``claim_plan_id``: never a flag a caller sets.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa

from cognis.store.models import PackageConfigurationRow, PackageLedgerRow, PackagePlanRow

RESOURCE_OWNED_BY_APP = "resource_owned_by_app"
# Ledger kinds whose resource is a document or file lineage Trash could take.
CONTENT_KINDS = ("rich_document", "duckdb_artifact", "data_artifact", "package_image")
DATA_KINDS = ("duckdb_artifact", "data_artifact")
# Every ledger kind this release writes. A newer replica can record other kinds during
# a rolling upgrade; readers, health and plans leave those rows alone for the release
# that knows them.
LEDGER_KINDS = frozenset(
    {
        *CONTENT_KINDS,
        "workflow",
        "schedule",
        "duckdb_rows",
        "artifact_grant",
        "agent",
        "hook_assignment",
        "mcp_server",
        "channel_account",
    }
)


@dataclass(frozen=True, slots=True)
class ApplyClaim:
    """The claim of the plan a package applier runs: its plan and the claim token."""

    plan_id: str
    token: str


@dataclass(frozen=True, slots=True)
class AppRelease:
    """What the uninstall of an app that moves its data to Trash lets go of.

    ``objects`` are the lineages of the setup's documents and files the uninstall moves
    to Trash: the setup's hold on them does not count. The setup still holds what it
    keeps, so Trash never bundles a kept file with a document. ``before`` are the
    lineages that go to Trash earlier in the same uninstall: their uses of what follows
    do not count. Everything else does, so nothing still used is moved, even when a
    later step fails.

    A plan previews with it (no ``claim``), counting ``before`` as already gone. The
    applier of the remove plan trashes with it holding ``claim``: Trash checks that
    claim in its own transaction, and a use from ``before`` is ignored only while that
    revision really is in Trash.
    """

    configuration_id: str
    objects: frozenset[str] = frozenset()
    before: frozenset[str] = frozenset()
    claim: ApplyClaim | None = None


@dataclass(frozen=True, slots=True)
class AppOwner:
    """An installed setup that owns a resource: its ID, its app's name and its owner."""

    configuration_id: str
    app: str
    owner_email: str
    project_id: str | None

    @property
    def details(self) -> dict[str, str]:
        """The error fields agents and clients read: the app and the setup."""
        return {"app": self.app, "configuration_id": self.configuration_id}

    @property
    def change_message(self) -> str:
        """Why a structural edit is refused, and how the change is made instead."""
        return f"This belongs to app {self.app}. {CHANGE_THE_APP}"


# How an installed app's structure changes: through a new version of the app and the plan
# its owner approves. A document's template is ``documents/<slug>.rich.json``.
CHANGE_THE_APP = (
    "Change the app instead: export its source, edit it (a document's template is in "
    "documents/), and release a new version for its owner to approve."
)


class OwnedByAppError(ValueError):
    """A structural change of an installed app's workflow or schedule outside its apply.

    A ``ValueError``, so callers that report invalid edits report it too; transports
    that can carry fields send :attr:`payload`.
    """

    code = RESOURCE_OWNED_BY_APP

    def __init__(self, owner: AppOwner, *, named: bool = True) -> None:
        super().__init__(
            owner.change_message if named else f"This belongs to an app. {CHANGE_THE_APP}"
        )
        self.owner = owner
        # Whether the caller may learn which app and setup (``may_read_setup``).
        self.named = named

    @property
    def details(self) -> dict[str, str]:
        """The app and its setup, for a caller who may read the setup."""
        return self.owner.details if self.named else {}

    @property
    def payload(self) -> dict[str, str]:
        """The refusal as tools and the API send it."""
        return {"code": self.code, "message": str(self), **self.details}


async def may_read_setup(db: Any, owner: AppOwner, viewer_email: str) -> bool:
    """Whether ``viewer_email`` may read the setup (``packages.access``): its owner, or
    a member of its project."""
    from cognis.core.packages.access import readable_configurations

    if owner.owner_email == viewer_email:
        return True
    readable = readable_configurations(viewer_email).where(
        PackageConfigurationRow.configuration_id == owner.configuration_id
    )
    return bool(await db.scalar(readable.with_only_columns(sa.literal(1))))


def _installed() -> Any:
    return sa.and_(
        PackageLedgerRow.configuration_id == PackageConfigurationRow.configuration_id,
        PackageConfigurationRow.status != "removed",
    )


async def app_owner(db: Any, kinds: tuple[str, ...], resource_id: str) -> AppOwner | None:
    """The installed setup whose ledger records ``resource_id`` as one of ``kinds``.

    ``resource_id`` is a document's or data file's lineage ID, a workflow ID or a
    schedule ID, as the ledger records them. An object is never in two installed setups
    (adoption refuses one another setup holds), so the first is the one.
    """
    row = (
        await db.execute(
            sa.select(
                PackageConfigurationRow.configuration_id,
                PackageConfigurationRow.title,
                PackageConfigurationRow.owner_email,
                PackageConfigurationRow.project_id,
            )
            .join(PackageLedgerRow, _installed())
            .where(PackageLedgerRow.resource_id == resource_id, PackageLedgerRow.kind.in_(kinds))
            .order_by(PackageConfigurationRow.configuration_id)
            .limit(1)
        )
    ).first()
    return AppOwner(*row) if row is not None else None


async def governing_derivations(
    db: Any, configuration_id: str, workflow_id: str, live: dict[str, Any]
) -> dict[str, dict[str, Any]]:
    """The fields of an app's workflow its manifest derives from the app's data
    (``WorkflowSpec.derived``: pointer to derivation, resolved), as the app's apply
    recorded them on the workflow's ledger row in the transaction that wrote the
    workflow (an empty map revokes them).

    The app computes them from current data at every apply and never reviews them; its
    own writers (Journal's ``journal_add_check`` keeps the collect program's tools in
    step with the checks) write the same value in between.

    A ledger row written before this record existed has none; until the setup's next
    apply writes it, the derivations are those of the newest fully applied plan whose
    reviewed definition ``live`` is, apart from those fields. That fallback exists only
    for setups applied before this release and can go once every installed setup has
    been applied again.
    """
    from cognis.core.packages.expressions import ExpressionError, substitute
    from cognis.core.packages.planner import normalized_workflow, without_digest_tag

    ledger = (
        await db.execute(
            sa.select(
                PackageLedgerRow.resource_key,
                PackageLedgerRow.resource_id,
                PackageLedgerRow.kind,
                PackageLedgerRow.detail,
            ).where(PackageLedgerRow.configuration_id == configuration_id)
        )
    ).all()
    for _, resource_id, kind, detail in ledger:
        if kind == "workflow" and resource_id == workflow_id and "derived" in (detail or {}):
            return dict(detail["derived"] or {})
    # Resources a plan made are placeholders in it, as its apply saw them; the setup's
    # ledger records what they became.
    created = {str(key): str(ref) for key, ref, _, _ in ledger}
    rows = await db.execute(
        sa.select(PackagePlanRow.operations)
        .where(
            PackagePlanRow.configuration_id == configuration_id,
            PackagePlanRow.status == "applied",
        )
        .order_by(PackagePlanRow.claimed_at.desc().nulls_last(), PackagePlanRow.plan_id.desc())
    )
    for operations in rows.scalars():
        for op in operations or []:
            if op.get("kind") != "workflow":
                continue
            try:
                payload = substitute(op.get("payload") or {}, created)
            except (KeyError, ExpressionError):
                # It names a resource the setup no longer records: not this workflow's.
                continue
            if payload.get("workflow_id") != workflow_id:
                continue
            # Only the newest applied operation on the workflow counts, and only for the
            # definition it reviewed: anything else derives nothing.
            derived = dict(payload.get("derived") or {})
            definition = payload.get("definition")
            if not derived or not isinstance(definition, dict):
                return {}
            masked, tag = list(derived), payload.get("digest_tag")
            try:
                governs = normalized_workflow(
                    without_digest_tag(live, tag), masked
                ) == normalized_workflow(without_digest_tag(definition, tag), masked)
            except ValueError:
                return {}
            return derived if governs else {}
    return {}


async def holds_claim(db: Any, configuration_id: str, claim: ApplyClaim | None) -> bool:
    """Whether ``claim`` is the live apply claim on that setup, read in the caller's
    transaction: its plan is applying under this token and the setup is claimed by it."""
    if claim is None:
        return False
    found = await db.scalar(
        sa.select(PackagePlanRow.plan_id)
        .join(
            PackageConfigurationRow,
            PackageConfigurationRow.claim_plan_id == PackagePlanRow.plan_id,
        )
        .where(
            PackagePlanRow.plan_id == claim.plan_id,
            PackagePlanRow.status == "applying",
            PackagePlanRow.claim_token == claim.token,
            PackageConfigurationRow.configuration_id == configuration_id,
        )
    )
    return found is not None


async def structure_owner(
    db: Any, kinds: tuple[str, ...], resource_id: str, claim: ApplyClaim | None = None
) -> AppOwner | None:
    """The app whose structure a change of ``resource_id`` would edit, unless ``claim`` is
    that app's applier; None when the change is allowed."""
    owner = await app_owner(db, kinds, resource_id)
    if owner is None or await holds_claim(db, owner.configuration_id, claim):
        return None
    return owner
