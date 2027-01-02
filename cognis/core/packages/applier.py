"""Apply a claimed package plan, operation by operation, through Cognis services.

Ownership and ordering (docs/specs/packages.md, Apply lifecycle):

- The claim (``package_plans.claim_token``) fences this worker. Every result and
  ledger write, and every mutation where the owning service has a transaction
  (SQL publications, workflow and schedule writes, document publication,
  grants), first runs a token-conditional UPDATE of the plan row in that same
  transaction. The UPDATE takes the plan row's write lock (on SQLite the
  database write lock) before anything else is written, so recovery, which
  changes the plan with the same kind of conditional write, either commits
  first and the worker writes nothing, or waits until the worker's transaction
  ends. Lock order is plan row, then configuration, workflow and schedule rows.
  A recovered plan's worker therefore cannot write anything further. The one
  exception is a workflow create: it checks the claim right after inserting the
  new row (no other transaction can hold that row), so its receipt can name the
  row it made.
- Each operation first records its attempt, then mutates with a recoverable
  identity derived from ``{plan_id}:{index}``, then writes its ledger row and
  result together. Nothing is retried blindly: a stale precondition fails the
  operation and the plan.
- An operation that stops between its mutation and its ledger row is settled
  before the plan ends (:meth:`Applier.settle`, by the failing worker or by
  recovery holding the claim), from the receipt or identity it left; a workflow
  replaced since (another row under the same ID) is not taken. Ownership is then
  only what the ledger records; planning never reads earlier plans.
- No DB transaction is held across the SQL runtime, artifact storage or another
  service call.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from collections.abc import Awaitable, Callable, Collection, Mapping
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from cognis.core.data_sql import controller_sql
from cognis.core.packages.adoption import (
    IN_PLACE,
    REFUSALS,
    NotAdoptable,
    adoptable,
    adopted_write,
    adoption_refusal,
)
from cognis.core.packages.adoption import in_place as recorded_in_place
from cognis.core.packages.agent_resources import (
    GROUP_FIELDS,
    assignment_digest,
    live_digests,
)
from cognis.core.packages.agent_resources import written_fields as agent_fields
from cognis.core.packages.config_schema import pointer_get
from cognis.core.packages.expressions import (
    COMPUTED_AT_APPLY,
    ExpressionError,
    digest12,
    has_placeholders,
    new_reference,
    sha256_12,
    substitute,
)
from cognis.core.packages.files import PackageFiles
from cognis.core.packages.live import (
    LiveReader,
    LiveReadError,
    PackageFailure,
    access_of,
    grant_in_use,
    maintain_batch,
    matching_schedule,
    owner_actor,
    people_shared_with,
    rejected_text,
    schedule_digest,
    share_written_at,
    workflow_in_use,
)
from cognis.core.packages.manifest import PackageImageSpec, read_package_image
from cognis.core.packages.ownership import LEDGER_KINDS, ApplyClaim, AppRelease
from cognis.core.packages.planner import (
    PackageError,
    canonical_hash,
    created_schedule_ids,
    deliverable_identity,
    image_identity,
    image_revisions,
    schedule_identity,
    set_pointer,
    shown_files,
)
from cognis.core.packages.references import (
    document_paths,
    foreign_paths,
    foreign_purposes,
    image_purpose,
    purpose_namespace,
    written_fields,
    written_schedule,
)
from cognis.core.workflow_management import workflow_definition_digest
from cognis.core.workflow_step_scope import GRANTING_ORIGINS
from cognis.store.compare_and_set import stored_text
from cognis.store.models import (
    DeliverableRow,
    PackageClaimRow,
    PackageConfigurationRow,
    PackageLedgerRow,
    PackagePlanRow,
    WorkflowRow,
)
from cognis.store.package_fences import lock_package

logger = logging.getLogger(__name__)

Fence = Callable[[AsyncSession], Awaitable[None]]
_SQL_ATTEMPTS = 4


class ApplyFenced(RuntimeError):
    """This worker no longer holds the plan's claim."""


class IncompleteApply(RuntimeError):
    """Every operation ran, but these (already settled) failed and stay to be retried."""

    def __init__(self, failed: list[int]) -> None:
        super().__init__(failed)
        self.failed = failed


class OperationStale(PackageFailure):
    """A resource is no longer what the plan expected."""

    code = "changed_since_review"


class DerivedChanged(RuntimeError):
    """A journal a derived value was read from has a newer revision."""


class ClaimConflict(OperationStale):
    """Another configuration manages the primary resource this plan made."""

    code = "adopt_conflict"


class Replaced(PackageFailure):
    """A resource an unfinished operation made was replaced before it was recorded."""

    code = "replaced"


class OutOfScope(PackageFailure):
    """A published package's operation names something it may not act on."""

    code = "out_of_scope"


def unknown_operation_kinds(operations: list[dict[str, Any]]) -> set[str]:
    """Kinds of a plan's operations this release cannot apply or settle.

    A newer replica can plan operations of new kinds during a rolling upgrade. This
    replica must neither start such a plan (it would fail after earlier operations
    wrote) nor recover one (it could not record what the unknown operation did), so
    both check this before they write anything.
    """
    return {op["kind"] for op in operations} - LEDGER_KINDS


def refuse_unknown_operations(operations: list[dict[str, Any]]) -> None:
    """Raise the typed refusal for a plan with operations of unknown kinds."""
    if unknown_operation_kinds(operations):
        raise PackageError(
            409,
            "plan_needs_newer_cognis",
            "A newer version of Cognis prepared these changes. Try again in a few minutes, "
            "when every part of Cognis runs that version.",
            details={"kinds": sorted(unknown_operation_kinds(operations))},
        )


# data_sql codes of a statement's own error() and of the guard view: their text can
# quote rows, so people read the package's words instead.
_SQL_REJECTED = frozenset({"sql_user_error", "sql_invalid_guard"})


def _now() -> datetime:
    return datetime.now(UTC)


class Applier:
    """Run one claimed plan for its owner, as the person or as an agent.

    ``agent_id`` and ``creation_origin`` are the caller's: schedules it creates or
    changes get that provenance and workflow edits re-derive their dependents' as
    an agent's edit does (``manage_schedules``, ``update_workflow``). The person
    acts with ``owner_configured`` and no agent.
    """

    def __init__(
        self,
        *,
        runtime: Any,
        plan: PackagePlanRow,
        configuration_id: str,
        claim_token: str,
        primary_key: str | None,
        agent_id: str | None = None,
        creation_origin: str = "owner_configured",
        picked: frozenset[str] = frozenset(),
        package_files: PackageFiles | None = None,
        in_place: bool = False,
        adopted: Mapping[str, tuple[str, str]] | None = None,
    ) -> None:
        self.runtime = runtime
        self.factory = runtime.session_factory
        self.plan_id = plan.plan_id
        self.owner = plan.owner_email
        # New data artifacts, documents and schedules, and workflows (bound), join it.
        self.project_id: str | None = plan.project_id
        self.package_id = plan.package_id
        self.version = plan.package_version
        # The owner's own got record the plan was made under (adoption checks it).
        self.audience_id = plan.audience_id
        self.action = plan.action
        # Instance and store setups own their workflows alone (bundled ones may share),
        # and act only on what their setup made and the documents the person picked
        # (``_check_scope``).
        self.instance = plan.release_digest is not None
        # What the person picked in the document fields of the reviewed config.
        self.picked = picked
        self.operations = list(plan.operations)
        self.configuration_id = configuration_id
        self.token = claim_token
        # How this worker proves to the services it writes through that it is the
        # setup's applier, the one writer of an installed app's structure (``ownership``).
        self.claim = ApplyClaim(plan.plan_id, claim_token)
        # What an uninstall with the app's data moves to Trash (``_trash``).
        self.trashing = frozenset(
            op["resource_id"] for op in self.operations if op["action"] == "trash"
        )
        self.primary_key = primary_key
        self.agent_id = agent_id
        self.creation_origin = creation_origin
        # The package's files, which images are saved from (``_image``).
        self.package_files = package_files
        # The claim found the release may adopt the owner's objects in place (``adoption``);
        # each object is checked again under its lock when it is recorded (``_in_place``).
        self.in_place = in_place
        # What the release adopts, by resource key: (kind, ID), from its manifest.
        self.adopted = dict(adopted or {})
        self.reader = LiveReader(self.factory, runtime.artifact_store, plan.owner_email)
        self.results: list[dict[str, Any]] = [{} for _ in self.operations]
        self.created: dict[str, str] = {}
        # Workflows this apply edited as a caller that may not grant approvals:
        # update_user_workflow took the approval of their schedules away.
        self.demoted: set[str] = set()

    # -- fencing and bookkeeping --------------------------------------------------------

    async def fence(self, db: AsyncSession) -> None:
        """Raise unless this worker still holds the plan's claim.

        A conditional write, so the plan row stays write-locked by this worker
        until the caller's transaction ends (see the module docstring).
        """
        held = await db.execute(
            sa.update(PackagePlanRow)
            .where(
                PackagePlanRow.plan_id == self.plan_id,
                PackagePlanRow.status == "applying",
                PackagePlanRow.claim_token == self.token,
            )
            .values(claimed_at=_now())
            .execution_options(synchronize_session=False)
        )
        if held.rowcount != 1:  # type: ignore[attr-defined]
            raise ApplyFenced(self.plan_id)

    def _fence_and(self, check: Fence) -> Fence:
        return self._both(self.fence, check)

    def _workflow_unclaimed(self, workflow_id: str) -> Fence:
        """Refuse a workflow ID another configuration's ledger holds (instance setups)."""

        async def check(db: AsyncSession) -> None:
            if not self.instance:
                return
            other = await db.scalar(
                sa.select(PackageLedgerRow.configuration_id)
                .where(
                    PackageLedgerRow.kind == "workflow",
                    PackageLedgerRow.resource_id == workflow_id,
                    PackageLedgerRow.configuration_id != self.configuration_id,
                )
                .limit(1)
            )
            if other is not None:
                raise ClaimConflict("Another setup already manages this workflow.")

        return check

    def _receipt(self, index: int, receipt: dict[str, Any]) -> Fence:
        """Fence, then record in the mutation's own transaction that it is this operation's.

        The receipt commits only with the mutation, so :meth:`settle` can tell a
        resource this operation made from one with the same ID or permission made by
        someone else. It lives only in the stored results, never in this worker's copy.
        """

        async def write(db: AsyncSession) -> None:
            await self.fence(db)
            stored = await db.scalar(
                sa.select(PackagePlanRow.operation_results).where(
                    PackagePlanRow.plan_id == self.plan_id
                )
            )
            results = [dict(item or {}) for item in stored or []]
            results[index] = {**results[index], "committed": receipt}
            await db.execute(
                sa.update(PackagePlanRow)
                .where(PackagePlanRow.plan_id == self.plan_id)
                .values(operation_results=results)
                .execution_options(synchronize_session=False)
            )

        return write

    @staticmethod
    def _both(first: Fence, second: Fence) -> Fence:
        async def combined(db: AsyncSession) -> None:
            await first(db)
            await second(db)

        return combined

    def _workflow_receipt(self, index: int, workflow_id: str) -> Fence:
        """The receipt of a workflow create, naming the row it inserted by its creation time."""

        async def write(db: AsyncSession) -> None:
            created_at = await db.scalar(
                sa.select(WorkflowRow.created_at).where(WorkflowRow.workflow_id == workflow_id)
            )
            receipt = {"resource_id": workflow_id, "created_at": _instant(created_at)}
            await self._receipt(index, receipt)(db)

        return write

    def _bound_to_project(self, workflow_id: str) -> Fence:
        """Bind a new workflow to the plan's project, in the transaction that creates it."""

        async def bind(db: AsyncSession) -> None:
            if self.project_id is not None:
                from cognis.store.queries import attach_project_workflow

                await attach_project_workflow(db, self.project_id, workflow_id)

        return bind

    async def _record(self, index: int, result: dict[str, Any], ledger: Any = None) -> None:
        """Write one operation's result, and its ledger change, in one fenced transaction."""
        results = list(self.results)
        results[index] = result
        async with self.factory() as db:
            if ledger is not None and _adopting(self.operations[index]):
                # The release must still be the owner's alone when an adoption is
                # recorded (``_in_place``): the package fence first, as the claim takes it,
                # so a change of its visibility or audiences waits for this transaction.
                await lock_package(db, self.package_id)
            await self.fence(db)
            await db.execute(
                sa.update(PackagePlanRow)
                .where(PackagePlanRow.plan_id == self.plan_id)
                .values(operation_results=results)
                .execution_options(synchronize_session=False)
            )
            if ledger is not None:
                configuration = await db.get(
                    PackageConfigurationRow, self.configuration_id, with_for_update=True
                )
                assert configuration is not None
                await ledger(db)
                configuration.ledger_version += 1
                configuration.updated_at = _now()
            await db.commit()
        # Only what committed: a rolled-back write leaves the stored results authoritative.
        self.results = results

    def _ledger_upsert(
        self,
        op: dict[str, Any],
        resource_id: str,
        *,
        digest: str | None = None,
        observed: str | None = None,
        detail: dict[str, Any] | None = None,
    ) -> Callable[[AsyncSession], Awaitable[None]]:
        async def write(db: AsyncSession) -> None:
            if op["resource_key"] == self.primary_key:
                # Checked before anything is written, so a conflict leaves the
                # transaction clean (settle() goes on with the other operations).
                other = await db.scalar(
                    sa.select(PackageClaimRow.configuration_id)
                    .where(
                        PackageClaimRow.owner_email == self.owner,
                        PackageClaimRow.package_id == self.package_id,
                        PackageClaimRow.primary_identity == resource_id,
                        PackageClaimRow.configuration_id != self.configuration_id,
                    )
                    .limit(1)
                )
                if other is not None:
                    raise ClaimConflict("Another setup already manages this.")
                await db.execute(
                    sa.update(PackageClaimRow)
                    .where(
                        PackageClaimRow.configuration_id == self.configuration_id,
                        PackageClaimRow.primary_identity == f"new:{self.configuration_id}",
                    )
                    .values(primary_identity=resource_id)
                )
            row = await db.get(PackageLedgerRow, (self.configuration_id, op["resource_key"]))
            if row is None:
                row = PackageLedgerRow(
                    configuration_id=self.configuration_id, resource_key=op["resource_key"]
                )
                db.add(row)
            row.kind = op["kind"]
            row.resource_id = resource_id
            row.payload_digest = digest
            row.observed_revision = observed
            row.detail = detail
            row.applied_at = _now()

        return write

    def _ledger_delete(self, op: dict[str, Any]) -> Callable[[AsyncSession], Awaitable[None]]:
        async def delete(db: AsyncSession) -> None:
            from cognis.core.packages.privacy import protecting_setup

            # Retained personal documents still need their lineage policy after removal.
            if op["kind"] in {"rich_document", "duckdb_artifact"} and await db.scalar(
                protecting_setup(op["resource_id"]).limit(1)
            ):
                return
            await db.execute(
                sa.delete(PackageLedgerRow).where(
                    PackageLedgerRow.configuration_id == self.configuration_id,
                    PackageLedgerRow.resource_key == op["resource_key"],
                )
            )

        return delete

    # -- preconditions ------------------------------------------------------------------

    async def current_expect(self, op: dict[str, Any]) -> dict[str, Any] | None:
        """The live state the plan's ``expect`` describes, or None when nothing is checked."""
        expect = op["expect"]
        payload = op["payload"]
        kind = op["kind"]
        if kind in {"mcp_server", "channel_account"} and not _adopting(op):
            from cognis.core.packages import integrations

            return await integrations.current_expect(self, op)
        if _adopting(op):
            async with self.factory() as db:
                try:
                    await adoptable(
                        db,
                        self.owner,
                        kind,
                        payload["adopt"],
                        project_id=self.project_id,
                        configuration_id=self.configuration_id,
                    )
                    still = True
                except NotAdoptable:
                    still = False
                await db.rollback()
            adopting: dict[str, Any] = {"adoptable": still}
            if "head" in expect:
                # An adopted document whose reviewed revision apply records.
                head = await self.reader.deliverable_head(payload["adopt"])
                adopting["head"] = head.deliverable_id if head else None
            return adopting
        if (
            op["action"] in {"kept", "trash"}
            or expect.get("absent")
            and kind
            in {
                "duckdb_artifact",
                "rich_document",
                "package_image",
            }
        ):
            return None
        if kind == "package_image":
            if op["action"] != "update":
                return None
            image = await self.reader.artifact(payload["lineage_id"])
            return {"head": image.artifact_id if image is not None else None}
        if kind == "duckdb_artifact":
            read = await self.reader.table(
                payload["artifact_id"],
                payload["alias"],
                **payload["meta"],
                keys={payload["version_key"], *expect["digests"]},
            )
            found: dict[str, Any] = {
                "version": read.values.get(payload["version_key"]),
                "digests": {name: read.values.get(name) for name in expect["digests"]},
            }
            if "project_id" in expect:
                live = await self.reader.artifact(payload["artifact_id"])
                found["project_id"] = live.project_id if live is not None else None
            return found
        if kind == "artifact_grant":
            if _has_new(payload["artifact_id"]):
                return None
            access = await self.reader.access(payload["artifact_id"], payload["agent_id"])
            current: dict[str, Any] = {
                "permission": access.effective,
                "explicit": access.explicit,
            }
            if op["action"] == "delete":
                reason = await self.reader.grant_in_use(
                    payload["artifact_id"],
                    payload["agent_id"],
                    self.configuration_id,
                    ignore_schedules=frozenset(payload["after_schedules"]),
                    workflow_ids=payload["workflow_ids"],
                    documents=payload["documents"],
                )
                current["in_use"] = reason
                expect.setdefault("in_use", None)
            return current
        if kind == "workflow":
            if _has_new(payload["workflow_id"]):
                return None
            digest = await self.reader.workflow_digest(payload["workflow_id"])
            workflow: dict[str, Any] = {"absent": True} if digest is None else {"digest": digest}
            # A workflow planned as already gone that exists again is simply stale.
            if op["action"] == "delete" and digest is not None and not expect.get("absent"):
                workflow["in_use"] = await self.reader.workflow_in_use(
                    payload["workflow_id"],
                    self.configuration_id,
                    frozenset(payload["after_schedules"]),
                )
                expect.setdefault("in_use", None)
            if "documents" in expect:
                # The app's documents left as they are, at the reviewed revision (a gone
                # one runs nothing).
                workflow["documents"] = {}
                for lineage, reviewed in expect["documents"].items():
                    head = await self.reader.deliverable_head(lineage)
                    workflow["documents"][lineage] = (
                        reviewed if head is None else head.deliverable_id
                    )
            return workflow
        if kind == "schedule":
            schedule: dict[str, Any] = {}
            row = None if expect.get("absent") else await self.reader.schedule(op["resource_id"])
            if row is None:
                schedule["absent"] = True
            else:
                schedule["digest"] = schedule_digest(row)
                if "grants" in expect:
                    schedule["grants"] = row.creation_origin in GRANTING_ORIGINS
            if (
                op["action"] == "create"
                and not self.instance
                and not has_placeholders(_match(payload))
            ):
                # Another schedule that fills the same place appeared since the review.
                # A published package never takes one over, so it never conflicts.
                rival = await self.reader.matching_schedule(_match(payload))
                schedule["absent"] = rival is None
            if "workflow_digest" in expect:
                schedule["workflow_digest"] = await self.reader.workflow_digest(
                    payload["workflow_id"]
                )
            return schedule
        if kind == "rich_document":
            head = await self.reader.deliverable_head(payload["lineage_id"])
            return {"head": head.deliverable_id if head else None}
        if kind == "duckdb_rows":
            if _has_new(payload["artifact_id"]):
                return None
            read = await self.reader.table(
                payload["artifact_id"],
                payload["alias"],
                payload["table"],
                payload["key_column"],
                payload["value_column"],
                keys=payload["rows"],
            )
            return {"rows": {name: read.values.get(name) for name in payload["rows"]}}
        if kind == "agent":
            agent = await self.reader.agent(payload["agent_id"])
            if "absent" in expect:
                return {"absent": agent is None}
            if agent is None:
                return {"groups": None}
            return {"groups": live_digests(agent, list(expect["groups"]))}
        if kind == "hook_assignment":
            assignment = await self.reader.hook_assignment(payload["agent_id"], payload["hook_id"])
            return {"assignment": assignment_digest(assignment)}
        return None

    async def stale_operations(self, ledger_version: int) -> list[int]:
        """Indexes of operations whose live state is no longer the planned one.

        A resource that can no longer be read (moved to Trash, access lost) is stale.
        A published package's operations are checked for scope first, so nothing outside
        it is read (``OutOfScope``).
        """
        if self.instance:
            await self._preflight_scope()
        stale = []
        for op in self.operations:
            expect = {
                key: value
                for key, value in op["expect"].items()
                if key not in {"ledger_version", "workflow_op"}
            }
            if op["expect"].get("ledger_version") != ledger_version:
                stale.append(op["index"])
                continue
            try:
                current = await self.current_expect({**op, "expect": expect})
            except LiveReadError:
                stale.append(op["index"])
                continue
            if current is not None and any(
                current.get(key) != value for key, value in expect.items()
            ):
                stale.append(op["index"])
        return stale

    # -- run ----------------------------------------------------------------------------

    async def run(self) -> None:
        """Apply every operation in order; a failure stops the plan (raises).

        One failure does not stop it: an existing document's update whose new revision
        the document checks refuse (``RichPayloadValidationError``, raised before
        anything is written). Nothing later in a plan reads what such an update writes,
        so the failure is recorded at once and the other operations still apply, except
        deletions: the earlier document stays live and may still use what they delete,
        so they wait with it. An update the plan's binding check already found failing
        on an incomplete setup (``blocked``) waits without running. The plan then ends
        with ``IncompleteApply``; the ledger keeps the earlier document and what was not
        deleted, so the next plan of the setup holds those again and nothing that applied.
        """
        from cognis.models.deliverable import RichPayloadValidationError

        deferred: list[int] = []
        for op in self.operations:
            index = op["index"]
            await self._record(index, {"index": index, "status": "running", "started_at": _iso()})
            if op.get("blocked"):
                where = op["blocked"].get("path")
                await self._defer(
                    op,
                    str(op["blocked"]["error_code"]),
                    "The app's document still fails on your data"
                    f"{f' at {where}' if where else ''}; it waits for a fixed version.",
                )
                deferred.append(index)
                continue
            if deferred and op["action"] == "delete":
                await self._defer(
                    op, "waits_for_document", "Waits until the app's document updates."
                )
                deferred.append(index)
                continue
            try:
                outcome = await self._apply(op)
            except RichPayloadValidationError as exc:
                if not (op["kind"] == "rich_document" and op["action"] == "update"):
                    raise
                code, message = failure_text(exc)
                logger.warning(
                    "package apply operation failed",
                    extra={
                        "extra_data": {
                            "plan_id": self.plan_id,
                            "operation": index,
                            "error_code": code,
                            "error_type": type(exc).__name__,
                        }
                    },
                )
                await self._defer(op, code, message)
                deferred.append(index)
                continue
            result = {
                "index": index,
                "status": "done",
                "started_at": self.results[index]["started_at"],
                "finished_at": _iso(),
                **outcome.result,
            }
            await self._record(index, result, outcome.ledger)
        if deferred:
            raise IncompleteApply(deferred)

    async def _defer(self, op: dict[str, Any], code: str, message: str) -> None:
        """Record an operation that wrote nothing and waits for a later plan: nothing
        to settle, and ``pending`` says the next plan holds it again."""
        index = op["index"]
        await self._record(
            index,
            {
                "index": index,
                "status": "failed",
                "started_at": self.results[index]["started_at"],
                "finished_at": _iso(),
                "error_code": code,
                "error": message,
                "pending": True,
                "resource_key": op["resource_key"],
            },
        )

    async def settle(self, failure: tuple[int, str, str] | None) -> None:
        """Record what this plan's unfinished operation committed, before the plan ends.

        Run with the claim held: by the worker whose apply failed, and by recovery
        after it took the claim over from a lost worker (no further write of that
        worker can commit). An operation can commit its mutation and then fail before
        its ledger row. Only the stored results say what it proved: the receipt a
        workflow create or a grant wrote in its own transaction, or an identity only
        this operation produces (its schedule ID, document ID or SQL publication
        call). Those effects get their ledger rows here, once, so later plans own
        exactly what the ledger records. ``failure`` (index, code, message) marks the
        failed operation with text the package wrote.
        """
        async with self.factory() as db:
            stored = await db.scalar(
                sa.select(PackagePlanRow.operation_results).where(
                    PackagePlanRow.plan_id == self.plan_id
                )
            )
        results = [dict(item or {}) for item in stored or []]
        results += [{} for _ in range(len(self.operations) - len(results))]
        created = {
            # Documents name the exact revision of an image (``_image``).
            op["resource_key"]: str(
                results[op["index"]]["revision" if op["kind"] == "package_image" else "resource_id"]
            )
            for op in self.operations
            if (
                op["action"] == "create"
                or (op["kind"] == "package_image" and op["action"] == "update")
            )
            and results[op["index"]].get("status") == "done"
            and results[op["index"]].get("resource_id")
        }
        found: list[tuple[dict[str, Any], str, Callable[[AsyncSession], Awaitable[None]]]] = []
        for op in self.operations:
            index = op["index"]
            item = results[index]
            if item.get("status") in {"running", "failed"}:
                made = await self._unrecorded(op, item, created)
                if made is not None:
                    found.append((item, *made))
                item.pop("committed", None)
            if failure is not None and failure[0] == index:
                item.update(
                    index=index,
                    status="failed",
                    error_code=failure[1],
                    error=failure[2],
                    finished_at=_iso(),
                )
        async with self.factory() as db:
            await self.fence(db)
            if found:
                configuration = await db.get(
                    PackageConfigurationRow, self.configuration_id, with_for_update=True
                )
                assert configuration is not None
                for item, resource_id, ledger in found:
                    try:
                        await ledger(db)
                    except (ClaimConflict, Replaced) as exc:
                        # Another setup adopted it, or the owner replaced it: not ours.
                        item.setdefault("error_code", exc.code)
                        item.setdefault("error", exc.message)
                        continue
                    item["resource_id"] = resource_id
                    configuration.ledger_version += 1
                configuration.updated_at = _now()
            await db.execute(
                sa.update(PackagePlanRow)
                .where(PackagePlanRow.plan_id == self.plan_id)
                .values(operation_results=results)
                .execution_options(synchronize_session=False)
            )
            await db.commit()
        self.results = results

    def _unreplaced_workflow(
        self, op: dict[str, Any], receipt: dict[str, Any], derived: dict[str, Any]
    ) -> Callable[[AsyncSession], Awaitable[None]]:
        """The ledger write of a created workflow, made only while it is still the row the
        operation inserted; checked under the workflow's row lock in the ledger transaction."""

        async def write(db: AsyncSession) -> None:
            from cognis.store.queries import get_workflow

            workflow_id = receipt["resource_id"]
            row = await get_workflow(db, workflow_id, for_update=True)
            if (
                row is None
                or row.owner_email != self.owner
                or row.is_system
                or _instant(row.created_at) != receipt.get("created_at")
            ):
                raise Replaced(
                    "The workflow was replaced. This app does not manage the replacement."
                )
            digest = workflow_definition_digest(dict(row.definition or {}))
            await self._ledger_upsert(op, workflow_id, digest=digest, detail={"derived": derived})(
                db
            )

        return write

    def _record_derived(self, op: dict[str, Any], derived: dict[str, Any]) -> Fence:
        """Record which fields of the workflow the app derives from its data, and how, on
        its ledger row, in the transaction that writes the workflow: what the ownership
        guard lets the app's own tools keep current outside apply (``ownership``)."""

        async def write(db: AsyncSession) -> None:
            row = await db.get(
                PackageLedgerRow, (self.configuration_id, op["resource_key"]), with_for_update=True
            )
            if row is not None:
                row.detail = {**(row.detail or {}), "derived": derived}

        return write

    def _unreplaced_share(
        self, op: dict[str, Any], receipt: dict[str, Any], detail: dict[str, Any]
    ) -> Callable[[AsyncSession], Awaitable[None]]:
        """The ledger write of a share, made only while no share change happened since the
        operation's; checked under the lineage lock every share change takes."""

        async def write(db: AsyncSession) -> None:
            from cognis.core.document_sharing import owned_document

            resource_id = receipt["resource_id"]
            artifact, agent = resource_id.rsplit(":", 1)
            try:
                await owned_document(db, "artifact", artifact, self.owner, lock=True)
            except LookupError:
                raise Replaced("The file is no longer available.") from None
            written = await share_written_at(db, self.owner, artifact, agent)
            if _instant(written) != receipt.get("share_at"):
                raise Replaced("The agent’s access changed. The app will leave it alone.")
            await self._ledger_upsert(op, resource_id, detail=detail)(db)

        return write

    async def _unrecorded(
        self, op: dict[str, Any], item: dict[str, Any], created: dict[str, str]
    ) -> tuple[str, Callable[[AsyncSession], Awaitable[None]]] | None:
        """The resource an unfinished operation provably made or upgraded, and its ledger."""
        receipt = item.get("committed")
        if op["kind"] == "package_image" and op["action"] in {"create", "update"}:
            from cognis.store.queries import get_artifact_record

            async with self.factory() as db:
                saved = await get_artifact_record(db, image_identity(self.plan_id, op["index"]))
                await db.rollback()
            if saved is None:
                return None
            return saved.lineage_id or saved.artifact_id, self._image_ledger(
                op, op["payload"], saved.lineage_id or saved.artifact_id, saved.artifact_id
            )
        if op["kind"] == "artifact_grant":
            if receipt is None:
                return None
            resource_id = receipt["resource_id"]
            detail = {key: receipt[key] for key in ("grant", "prior_explicit", "permission")}
            return resource_id, self._unreplaced_share(op, receipt, detail)
        if op["kind"] == "agent":
            # The receipt committed with the agent's write.
            if receipt is None:
                return None
            detail = self._agent_detail(op, receipt["groups"])
            return receipt["resource_id"], self._ledger_upsert(
                op, receipt["resource_id"], detail=detail
            )
        if op["kind"] == "hook_assignment":
            # Its ledger row and ledger version committed with its receipt (``_hook``):
            # nothing is left to record.
            if receipt is not None:
                item["resource_id"] = receipt["resource_id"]
            return None
        if adopted_write(op):
            # The revision only this operation writes, in the adopted document's lineage.
            from cognis.store.queries import get_deliverable

            lineage = op["payload"]["lineage_id"]
            async with self.factory() as db:
                written = await get_deliverable(db, deliverable_identity(self.plan_id, op["index"]))
            if written is None or (written.lineage_id or written.deliverable_id) != lineage:
                return None
            try:
                document = substitute(op["payload"], created)["document"]
            except (KeyError, ExpressionError):
                return None
            return lineage, self._ledger_upsert(
                op,
                lineage,
                digest=canonical_hash(document),
                observed=written.deliverable_id,
                detail={IN_PLACE: True},
            )
        if op["kind"] in {"mcp_server", "channel_account"}:
            from cognis.core.packages import integrations

            return await integrations.unrecorded(self, op)
        if op["action"] != "create":
            return None
        try:
            payload = substitute(op["payload"], created)
        except (KeyError, ExpressionError):
            # It names a resource that was never created, so it never ran.
            return None
        index = op["index"]
        if op["kind"] == "workflow":
            if receipt is None:
                return None
            return payload["workflow_id"], self._unreplaced_workflow(
                op, receipt, payload.get("derived") or {}
            )
        if op["kind"] == "schedule":
            schedule = await self.reader.schedule(schedule_identity(self.plan_id, index))
            if schedule is None:
                return None
            return schedule.schedule_id, self._ledger_upsert(
                op, schedule.schedule_id, digest=schedule_digest(schedule)
            )
        if op["kind"] == "duckdb_artifact":
            data = await self.reader.published_by_call([f"{self.plan_id}:{index}"])
            if data is None:
                return None
            lineage = data.lineage_id or data.artifact_id
            return lineage, self._ledger_upsert(op, lineage)
        if op["kind"] == "rich_document":
            head = await self.reader.deliverable_head(deliverable_identity(self.plan_id, index))
            if head is None:
                return None
            lineage = head.lineage_id or head.deliverable_id
            return lineage, self._ledger_upsert(
                op,
                lineage,
                digest=canonical_hash(payload["digest_source"]),
                observed=head.deliverable_id,
                detail={"adopted": False, "language": payload.get("language")},
            )
        return None

    async def _apply(self, op: dict[str, Any]) -> Outcome:
        if op["action"] == "kept":
            detached = op.get("detail") in {"detached", "in_use"}
            return Outcome(
                {"resource_id": op["resource_id"], "detail": op.get("detail")},
                self._ledger_delete(op) if detached else None,
            )
        if _adopting(op):
            await self._check_scope(op, op["payload"])
            return self._in_place(op)
        if op["action"] == "trash":
            if self.instance:
                await self._check_scope(op, op["payload"])
            return await self._trash(op)
        handler = {
            "duckdb_artifact": self._artifact,
            "artifact_grant": self._grant,
            "workflow": self._workflow,
            "schedule": self._schedule,
            "rich_document": self._document,
            "duckdb_rows": self._rows,
            "package_image": self._image,
            "agent": self._agent,
            "hook_assignment": self._hook,
            "mcp_server": self._integration,
            "channel_account": self._integration,
        }[op["kind"]]
        payload = substitute(op["payload"], self.created)
        if self.instance:
            await self._check_scope(op, payload)
        return await handler(op, payload)

    async def _integration(self, op: dict[str, Any], payload: dict[str, Any]) -> Outcome:
        from cognis.core.packages import integrations

        return await integrations.apply(self, op, payload)

    def _in_place(self, op: dict[str, Any]) -> Outcome:
        """Adopt one of the owner's objects as it is: nothing is written to it.

        The ledger row is written only after the object is locked and found, in that same
        transaction, to still be the owner's to adopt (owned, live, in the setup's project
        or none, held by no other setup): a change after the review makes the operation
        stale and records nothing.
        """
        resource_id = op["payload"]["adopt"]
        # An adopted document with a template: the revision found equal to it is recorded
        # (``Planner._plan_adopted_document``), on adoption and when a release adds it.
        reviewed: str | None = op["payload"].get("head")
        if op["action"] == "noop" and reviewed is None:
            return Outcome({"resource_id": resource_id, "detail": IN_PLACE}, None)

        async def head_as_reviewed(db: AsyncSession) -> None:
            from cognis.store.document_locks import lock_document_lineages
            from cognis.store.queries import get_deliverable_lineage_head

            await lock_document_lineages(db, DeliverableRow, [resource_id])
            head = await get_deliverable_lineage_head(db, resource_id)
            if head is None or head.deliverable_id != reviewed:
                raise OperationStale("The document changed since your review.")

        async def ledger(db: AsyncSession) -> None:
            if reviewed is None:
                await self._ledger_upsert(op, resource_id, detail={IN_PLACE: True})(db)
                return
            await self._ledger_upsert(
                op,
                resource_id,
                digest=op["payload"]["digest"],
                observed=reviewed,
                detail={IN_PLACE: True},
            )(db)

        if op["action"] == "noop":

            async def observed(db: AsyncSession) -> None:
                await head_as_reviewed(db)
                await ledger(db)

            return Outcome({"resource_id": resource_id, "detail": IN_PLACE}, observed)

        async def record(db: AsyncSession) -> None:
            refusal = await adoption_refusal(
                db,
                owner=self.owner,
                package_id=self.package_id,
                version=self.version,
                audience_id=self.audience_id,
                agent_id=self.agent_id,
            )
            if refusal is not None:
                raise OperationStale(REFUSALS[refusal])
            try:
                found = await adoptable(
                    db,
                    self.owner,
                    op["kind"],
                    resource_id,
                    project_id=self.project_id,
                    configuration_id=self.configuration_id,
                    lock=True,
                )
            except NotAdoptable as exc:
                # Not the object's name: a failed apply's text is kept on the setup, which
                # other members of its project read.
                raise OperationStale("This changed since your review.") from exc
            if found.id != resource_id:
                raise OperationStale("This changed since your review.")
            if reviewed is not None:
                # Under the lineage lock ``adoptable`` took.
                await head_as_reviewed(db)
            await ledger(db)

        return Outcome({"resource_id": resource_id, "detail": IN_PLACE}, record)

    async def _trash(self, op: dict[str, Any]) -> Outcome:
        """Move one of the app's documents or data files to Trash (uninstall with its data).

        As the owner, through Trash and its in-use check, with this remove plan's claim
        releasing the setup's own hold and the uses of the app's documents this plan
        trashes too. Anything else that uses it or shares it, found since the review,
        makes the operation stale: the plan never deletes what it said it keeps.
        """
        from cognis.core.content_lifecycle import (
            ContentInUseError,
            ContentLifecycleError,
            LifecycleActor,
        )

        lifecycle = self.runtime.content_lifecycle
        if lifecycle is None:
            raise RuntimeError("package apply has no Trash service")
        lineage = op["resource_id"]
        document = op["kind"] == "rich_document"
        head = await (
            self.reader.deliverable_head(lineage) if document else self.reader.artifact(lineage)
        )
        if head is None:
            # Already in Trash or deleted: nothing is left to move.
            return Outcome({"resource_id": lineage, "detail": "gone"}, self._ledger_delete(op))
        grant_kind = "deliverable" if document else "artifact"

        async def unshared(db: AsyncSession) -> None:
            # Under Trash's lineage lock, which sharing takes too.
            await self.fence(db)
            if await people_shared_with(db, self.owner, grant_kind, lineage):
                raise OperationStale("It was shared with other people since your review.")

        try:
            result = await lifecycle.trash(
                # The owner's delete, whoever applies; the entry names the applying agent.
                LifecycleActor(kind="person", email=self.owner, agent_id=self.agent_id),
                grant_kind,
                head.deliverable_id if isinstance(head, DeliverableRow) else head.artifact_id,
                reason="Removed with its app",
                guard=unshared,
                release=AppRelease(
                    self.configuration_id,
                    self.trashing,
                    # Uses of what this plan moved before count no more, but only while
                    # it is in Trash (Trash checks that per revision).
                    before=frozenset(
                        earlier["resource_id"]
                        for earlier in self.operations[: op["index"]]
                        if earlier["action"] == "trash"
                    ),
                    claim=self.claim,
                ),
            )
        except ContentInUseError as exc:
            raise OperationStale(
                "Something outside the app uses it now. Review the removal again."
            ) from exc
        except ContentLifecycleError as exc:
            raise PackageFailure("It could not be moved to Trash.", exc.code) from exc
        return Outcome(
            {"resource_id": lineage, "detail": "trashed", "trash_id": result.entry.trash_id},
            self._ledger_delete(op),
        )

    async def _preflight_scope(self) -> None:
        """Check the scope of every operation before preflight reads its target.

        Earlier operations of the plan are not done yet, so the workflows it makes count
        as the setup's, and what it creates stands in under a name no live resource has
        (``pending:<key>``); the operation is checked again with the real IDs when it
        runs.
        """
        pending = {
            op["resource_key"]: f"pending:{op['resource_key']}"
            for op in self.operations
            # A changed image is saved under a new revision ID, too.
            if op["action"] == "create"
            or (op["kind"] == "package_image" and op["action"] == "update")
        }
        made = frozenset(pending.values())
        workflows: set[str] = set()
        for op in self.operations:
            if op["action"] == "kept":
                continue
            payload = substitute(op["payload"], pending)
            await self._check_scope(op, payload, made, frozenset(workflows))
            if op["kind"] == "workflow" and op["action"] != "delete":
                workflows.add(payload["adopt"] if _adopting(op) else payload["workflow_id"])

    async def _check_scope(
        self,
        op: dict[str, Any],
        payload: dict[str, Any],
        pending: frozenset[str] = frozenset(),
        ahead: frozenset[str] = frozenset(),
    ) -> None:
        """Refuse an operation of a published package that names something outside its scope.

        A published (instance or store) package acts only on what its setup made and
        its ledger records, and names only those and the documents the person picked
        (docs/specs/apps-store.md, E1). This checks the operation's actual target, never
        what the plan says about it. The ledger is read with the claim held: every
        ledger write fences on the claim, so it cannot change before this operation's
        own fenced write. Schedules count as the setup's only when its plans made them
        (``created_schedule_ids``).
        """
        async with self.factory() as db:
            await self.fence(db)
            ledger: dict[str, tuple[str, str]] = {}
            # Keys of the objects the setup adopted in place.
            adopted_keys: set[str] = set()
            # Every revision the setup saved of its images: its documents may show any.
            images: set[str] = set()
            for resource_key, ledger_kind, resource_id, detail in await db.execute(
                sa.select(
                    PackageLedgerRow.resource_key,
                    PackageLedgerRow.kind,
                    PackageLedgerRow.resource_id,
                    PackageLedgerRow.detail,
                ).where(PackageLedgerRow.configuration_id == self.configuration_id)
            ):
                ledger[resource_key] = (ledger_kind, resource_id)
                if recorded_in_place(detail):
                    adopted_keys.add(resource_key)
                if ledger_kind == "package_image":
                    images.update(image_revisions(detail))
            # Only a change of an existing schedule needs its provenance.
            made = (
                await created_schedule_ids(db, self.configuration_id)
                if op["kind"] == "schedule" and op["action"] != "create"
                else set()
            )
            await db.rollback()
        # ``pending``: stand-ins of what this plan creates (preflight).
        data = pending | {
            resource_id for held, resource_id in ledger.values() if held == "duckdb_artifact"
        }
        documents = (
            data
            | images
            | {
                resource_id
                for held, resource_id in ledger.values()
                if held in {"rich_document", "data_artifact"}
            }
        )
        # ``ahead``: workflows earlier operations of this plan make (preflight); without
        # the ones this plan deletes, which nothing it writes may run.
        workflows = (
            ahead | {resource_id for held, resource_id in ledger.values() if held == "workflow"}
        ) - {
            other["payload"].get("workflow_id")
            for other in self.operations
            if other["kind"] == "workflow" and other["action"] == "delete"
        }
        recorded = ledger.get(op["resource_key"])
        kind, action, key = op["kind"], op["action"], op["resource_key"]

        def own(planned: Any, resolved: Any, among: Collection[str]) -> bool:
            # A document this plan created is named only by the planner's exact reference.
            if isinstance(planned, dict) and planned != new_reference(str(planned.get("$new"))):
                return False
            return isinstance(resolved, str) and resolved in among

        def recorded_as(resource_id: Any) -> bool:
            return recorded == (kind, resource_id)

        planned = op["payload"]
        if action == "trash":
            # Only what the ledger records under the key goes to Trash.
            allowed = recorded_as(op["resource_id"])
        elif _adopting(op):
            # Only a release the claim found may adopt in place, and only the object its
            # manifest names for the key (``_in_place`` checks it again under its lock).
            allowed = (
                self.in_place
                and self.adopted.get(key) == (kind, planned["adopt"])
                and planned["adopt"] == op["resource_id"]
            )
        elif adopted_write(op):
            # A document the setup adopted, written from the app's template: only with a
            # release the claim found may adopt in place, and only the document its
            # manifest names for the key and its ledger records as adopted. What it names
            # is its owner's (``adoption.adopted_write``), so that is not judged below.
            allowed = (
                self.in_place
                and key in adopted_keys
                and self.adopted.get(key) == (kind, payload["lineage_id"])
                and recorded_as(payload["lineage_id"])
            )
        elif kind == "duckdb_rows":
            allowed = own(planned["artifact_id"], payload["artifact_id"], data)
        elif kind == "artifact_grant":
            allowed = (
                # The share it changes back is the one the ledger records.
                recorded_as(op["resource_id"])
                and f"{payload['artifact_id']}:{payload['agent_id']}" == op["resource_id"]
                if action == "delete"
                else own(planned["artifact_id"], payload["artifact_id"], data)
            )
        elif kind == "workflow":
            # Instance workflow IDs are derived from the setup (B1); a new one is the
            # setup's (only apps may create such IDs), an existing one only by its ledger.
            allowed = (
                payload["workflow_id"]
                == f"pkg-{sha256_12(self.package_id + self.configuration_id)}-{key}"
                and (action == "create" or recorded_as(payload["workflow_id"]))
            ) and all(
                own(planned["derived"][pointer]["artifact"], spec["artifact"], data)
                for pointer, spec in (payload.get("derived") or {}).items()
            )
        elif kind == "schedule":
            # A schedule the setup made, watching only the setup's own documents.
            made_here = action == "create" or (
                recorded_as(op["resource_id"]) and op["resource_id"] in made
            )
            watches = (
                planned.get("trigger_lineages") or [],
                payload.get("trigger_lineages") or [],
            )
            allowed = made_here and (
                action not in {"create", "update"}
                or len(watches[0]) == len(watches[1])
                and all(
                    own(before, after, documents) for before, after in zip(*watches, strict=True)
                )
            )
            # Preflight reads the workflow of every schedule it keeps, too.
            if action != "delete":
                allowed = allowed and payload.get("workflow_id") in workflows
        elif kind == "agent":
            # Only an agent the setup made: a new one, or the one its ledger records.
            allowed = action == "create" or recorded_as(payload["agent_id"])
        elif kind == "hook_assignment":
            # Only for an agent of the setup: recorded, or one this plan creates.
            setup_agents = {
                resource_id for held, resource_id in ledger.values() if held == "agent"
            } | {
                other["payload"]["agent_id"]
                for other in self.operations
                if other["kind"] == "agent" and other["action"] == "create"
            }
            allowed = payload["agent_id"] in setup_agents and (
                action != "delete" or recorded_as(op["resource_id"])
            )
        elif kind in {"mcp_server", "channel_account"}:
            # Only what the setup made, and never a local server (it runs code).
            allowed = (action == "create" or recorded_as(op["resource_id"])) and payload.get(
                "transport"
            ) != "stdio"
        elif action == "create":
            allowed = True
        elif kind == "duckdb_artifact":
            allowed = recorded_as(payload["artifact_id"])
        else:
            allowed = recorded_as(payload["lineage_id"])
        if allowed and action in {"create", "update"} and not adopted_write(op):
            # What it writes names only the setup's documents, what this plan made and
            # what the person picked (``references``), as substituted now.
            names = documents | set(self.created.values()) | self.picked
            if kind == "rich_document":
                written = payload["document"]
                allowed = not document_paths(written, names, workflows.__contains__)
            elif kind == "schedule":
                written = written_schedule(payload)
                allowed = payload["workflow_id"] in workflows and not (
                    foreign_paths(written, names)
                )
            else:
                written = written_fields(kind, payload)
                allowed = not foreign_paths(written, names)
            # And uses only its own file labels.
            allowed = allowed and not foreign_purposes(written, self.package_id)
        if not allowed:
            logger.warning(
                "package operation out of scope",
                extra={
                    "extra_data": {
                        "plan_id": self.plan_id,
                        "operation": op["index"],
                        "kind": kind,
                        "action": action,
                    }
                },
            )
            raise OutOfScope("The app can only change its own data and the documents you pick.")

    # -- duckdb_artifact ----------------------------------------------------------------

    async def _sql(
        self,
        arguments: dict[str, Any],
        call_id: str,
        check: Fence | None = None,
        project_id: str | None = None,
        save_purpose: str | None = None,
        on_save: Callable[[AsyncSession, str], Awaitable[None]] | None = None,
    ) -> Any:
        result = await controller_sql(
            arguments,
            save_purpose=save_purpose,
            on_save=on_save,
            factory=self.factory,
            store=self.runtime.artifact_store,
            actor=owner_actor(self.owner),
            call_id=call_id,
            fence=self._fence_and(check) if check else self.fence,
            project_id=project_id,
            apply_claim=self.claim,
        )
        value = json.loads(result.output)
        if result.is_error:
            upstream = str(value.get("code") or "unknown")
            if upstream == "conflict":
                return None
            logger.warning(
                "package data write failed",
                extra={
                    "extra_data": {
                        "plan_id": self.plan_id,
                        "call_id": call_id,
                        "upstream_code": upstream,
                        "error_class": value.get("error_class"),
                        "rule": value.get("rule"),
                        "rows": value.get("rows"),
                    }
                },
            )
            if upstream in _SQL_REJECTED:
                raise PackageFailure(rejected_text(value), "data_rejected")
            raise PackageFailure("The app could not save the data.", "sql_commit_failed")
        return value

    async def _maintain(
        self,
        op: dict[str, Any],
        lineage: str,
        alias: str,
        meta: dict[str, str],
        steps: list[dict[str, Any]],
        expected: dict[str, Any] | None,
        upgrade: tuple[str, str] | None = None,
    ) -> None:
        """Run stale maintain SQL and store its digests, in one commit on the current head.

        ``upgrade`` names the version row and the version the steps must leave in it;
        a migration that does not set it commits nothing.
        """
        for attempt in range(_SQL_ATTEMPTS):
            read = await self.reader.table(
                lineage, alias, **meta, keys={*(expected or {}), *(s["digest_row"] for s in steps)}
            )
            if expected is not None and any(
                read.values.get(name) != value for name, value in expected.items()
            ):
                raise OperationStale("The way the app updates its data changed since your review.")
            statements, params = maintain_batch(alias, meta, steps, upgrade)
            committed = await self._sql(
                {
                    "sources": {alias: lineage},
                    "sql": statements,
                    "params": params,
                    "commit": "package: maintain",
                    "expected": {alias: read.head},
                },
                f"{self.plan_id}:{op['index']}:maintain:{attempt}",
            )
            if committed is not None:
                return
        raise OperationStale("The data kept changing while the app tried to save it.", "head_moved")

    def _held(self, lineage: str) -> Fence:
        """Hold an existing document or data file the ledger starts to record, as every
        writer of a new use does (``content_dependencies``): until the ledger write
        commits, Trash waits; one that committed first makes the operation stale."""

        async def hold(db: AsyncSession) -> None:
            from cognis.store.document_locks import hold_content

            if await hold_content(db, lineages=[lineage]):
                raise OperationStale("It was moved to Trash since your review.")

        return hold

    async def _artifact(self, op: dict[str, Any], payload: dict[str, Any]) -> Outcome:
        if op["action"] in {"adopt", "noop"}:
            lineage = payload["artifact_id"]
        elif op["action"] == "create":
            purpose = payload.get("purpose")
            if purpose is not None and purpose != purpose_namespace(self.package_id):
                raise OperationStale("The file label changed.", "changed_since_review")

            async def register(db: AsyncSession, ref: str) -> None:
                await self._ledger_upsert(op, ref)(db)

            created = await self._sql(
                {
                    "sql": payload["create_sql"],
                    "params": payload["create_params"],
                    "save_as": {"format": "duckdb"},
                },
                f"{self.plan_id}:{op['index']}",
                project_id=self.project_id,
                save_purpose=purpose,
                on_save=register,
            )
            if created is None:
                raise OperationStale("A file for this setup already exists.")
            lineage = created["artifact_id"]
            await self._maintain(
                op, lineage, payload["alias"], payload["meta"], payload["maintain"], None
            )
            self.created[op["resource_key"]] = lineage
        else:
            lineage = payload["artifact_id"]
            await self._maintain(
                op,
                lineage,
                payload["alias"],
                payload["meta"],
                payload["maintain"],
                op["expect"]["digests"] | {payload["version_key"]: op["expect"]["version"]},
                upgrade=(
                    (payload["version_key"], payload["upgrade_to"])
                    if "upgrade_to" in payload
                    else None
                ),
            )
        ledger = None
        if op["action"] == "adopt":
            ledger = self._both(self._held(lineage), self._ledger_upsert(op, lineage))
        elif op["action"] not in {"create", "noop"}:
            ledger = self._ledger_upsert(op, lineage)
        return Outcome({"resource_id": lineage}, ledger)

    # -- artifact_grant -----------------------------------------------------------------

    async def _grant(self, op: dict[str, Any], payload: dict[str, Any]) -> Outcome:
        from cognis.core.artifact_sharing import manage_document_shares
        from cognis.core.document_sharing import owned_document

        artifact, agent = payload["artifact_id"], payload["agent_id"]
        resource_id = f"{artifact}:{agent}"
        expected = op["expect"].get("permission")
        expected_explicit = op["expect"].get("explicit")
        if op["action"] in {"adopt", "noop"}:
            made = op.get("detail") in {"created", "upgraded"}
            detail = {
                "grant": op.get("detail") if made else "observed",
                "permission": payload["permission"] if made else expected,
                "prior_explicit": payload.get("prior_explicit"),
            }
            ledger = self._ledger_upsert(op, resource_id, detail=detail)
            return Outcome({"resource_id": resource_id}, None if op["action"] == "noop" else ledger)
        async with self.factory() as db:
            await self.fence(db)
            document = await owned_document(db, "artifact", artifact, self.owner, lock=True)
            access = await access_of(db, document, self.owner, agent)
            if (access.effective, access.explicit) != (expected, expected_explicit):
                raise OperationStale("The agent’s access changed since your review.")
            if op["action"] == "delete":
                reason = await grant_in_use(
                    db,
                    self.owner,
                    artifact,
                    agent,
                    self.configuration_id,
                    ignore_schedules=frozenset(payload["after_schedules"]),
                    workflow_ids=payload["workflow_ids"],
                    documents=payload["documents"],
                )
                if reason:
                    raise OperationStale(f"The agent still needs access: {reason}.")
                # Only the explicit share the package wrote goes back to what it was.
                restore = payload.get("restore")
                await manage_document_shares(
                    db,
                    owner_email=self.owner,
                    owner_agent_id=None,
                    content_ref=artifact,
                    action="grant" if restore else "revoke",
                    configuration_id=self.configuration_id,
                    agent_id=agent,
                    permission=restore or "read",
                )
            else:
                await manage_document_shares(
                    db,
                    owner_email=self.owner,
                    owner_agent_id=None,
                    content_ref=artifact,
                    action="grant",
                    configuration_id=self.configuration_id,
                    agent_id=agent,
                    permission=payload["permission"],
                )
                detail = {
                    "grant": "created" if expected is None else "upgraded",
                    "prior_explicit": expected_explicit,
                    "permission": payload["permission"],
                }
                share_at = _instant(await share_written_at(db, self.owner, artifact, agent))
                receipt = {"resource_id": resource_id, "share_at": share_at, **detail}
                await self._receipt(op["index"], receipt)(db)
            await db.commit()
        if op["action"] == "delete":
            return Outcome({"resource_id": resource_id}, self._ledger_delete(op))
        return Outcome(
            {"resource_id": resource_id, "detail": detail["grant"]},
            self._ledger_upsert(op, resource_id, detail=detail),
        )

    @staticmethod
    def _agent_detail(op: dict[str, Any], groups: dict[str, str]) -> dict[str, Any]:
        return {"groups": groups, "kept_groups": op["payload"].get("kept_groups", [])}

    async def _agent(self, op: dict[str, Any], payload: dict[str, Any]) -> Outcome:
        """Create the agent, or write the groups the plan writes and nothing else.

        The agent and the operation's receipt commit together; the memory provider
        learns a new or changed identity after that commit (``agent_writes``).
        """
        from cognis.core.agent_writes import (
            AgentExists,
            AgentWriteError,
            identity_changed,
            insert_agent,
            new_agent_definition,
            prepare_agent_update,
            sync_agent_identity,
        )
        from cognis.core.packages.agent_resources import blank_agent
        from cognis.core.setup import set_main_assistant_if_unset
        from cognis.store.models import Agent
        from cognis.store.queries import update_agent

        agent_id, groups = payload["agent_id"], payload["groups"]
        detail = self._agent_detail(op, groups)
        result = {"resource_id": agent_id, "detail": op.get("detail")}
        if op["action"] == "noop":
            if not payload.get("record", True):
                return Outcome(result, None)
            return Outcome(result, self._ledger_upsert(op, agent_id, detail=detail))
        receipt = self._receipt(op["index"], {"resource_id": agent_id, "groups": groups})
        previous: str | None = None
        try:
            async with self.factory() as db:
                if op["action"] == "create":
                    fields = agent_fields(blank_agent(), payload["writes"])
                    name = fields.pop("name")
                    fields.pop("display_name", None)
                    fields.update(agent_type="primary", status="active")
                    definition = new_agent_definition(
                        agent_id=agent_id,
                        owner_email=self.owner,
                        name=name,
                        fields=fields,
                        memory=self.runtime.memory,
                    )
                    await receipt(db)
                    try:
                        row = await insert_agent(db, definition, fields)
                    except AgentExists as exc:
                        raise OperationStale(
                            "An agent with this ID was made since your review."
                        ) from exc
                    if payload.get("main_assistant", False):
                        # The resolver sorts agents by creation time: reload it as stored,
                        # so the new row compares with the others on every backend.
                        await db.flush()
                        await db.refresh(row)
                        # Only a main assistant the person chose stays; the resolver's
                        # fallback (any of their agents) is no choice.
                        await set_main_assistant_if_unset(db, self.owner, agent_id)
                    identity = True
                else:
                    found = (
                        await db.execute(
                            sa.select(
                                Agent, *(stored_text(getattr(Agent, f)) for f in GROUP_FIELDS)
                            )
                            .where(Agent.agent_id == agent_id)
                            .with_for_update()
                            .execution_options(populate_existing=True)
                        )
                    ).one_or_none()
                    if found is None or found[0].owner_email != self.owner:
                        raise OperationStale("The agent is gone or no longer yours.")
                    row, *texts = found
                    expected = op["expect"]["groups"]
                    if live_digests(row, list(expected)) != expected:
                        raise OperationStale("The agent changed since your review.")
                    updates, before = await prepare_agent_update(
                        db, row, agent_fields(row, payload["writes"]), memory=self.runtime.memory
                    )
                    identity = identity_changed(row, updates)
                    previous = before.compose_personality() or before.system_prompt
                    await receipt(db)
                    # Only while the agent is still as checked above: on SQLite the read
                    # held no lock, and the person may have changed it since.
                    if not await update_agent(
                        db,
                        agent_id,
                        updates=updates,
                        unchanged_since=dict(zip(GROUP_FIELDS, texts, strict=True)),
                    ):
                        raise OperationStale("The agent changed since your review.")
                await db.commit()
                await db.refresh(row)
        except AgentWriteError as exc:
            raise PackageFailure(exc.message, "agent_invalid") from exc
        if identity:
            await sync_agent_identity(
                self.factory, self.runtime.memory, row, previous_content=previous
            )
        return Outcome(result, self._ledger_upsert(op, agent_id, detail=detail))

    def _hook_ledger(
        self, op: dict[str, Any], resource_id: str
    ) -> Callable[[AsyncSession], Awaitable[None]]:
        """The ledger row of a hook assignment the operation leaves as planned.

        Merged into the row under its lock: the assignment from before the app first
        changed it (``prior``) is never lost.
        """
        from cognis.core.packages.agent_resources import group_digest

        payload = op["payload"]

        async def write(db: AsyncSession) -> None:
            existing = await db.scalar(
                sa.select(PackageLedgerRow)
                .where(
                    PackageLedgerRow.configuration_id == self.configuration_id,
                    PackageLedgerRow.resource_key == op["resource_key"],
                )
                .with_for_update()
            )
            kept = dict(existing.detail or {}) if existing is not None else {}
            if existing is not None and existing.resource_id != resource_id:
                kept = {}
            detail = {
                **kept,
                "on_remove": payload.get("on_remove", "off"),
                "hook": op["detail"],
            }
            digest = group_digest(payload["assignment"])
            if op["action"] in {"create", "update"} and "prior" not in detail:
                detail["prior"] = payload["prior"]
            await self._ledger_upsert(op, resource_id, digest=digest, detail=detail)(db)

        return write

    async def _hook(self, op: dict[str, Any], payload: dict[str, Any]) -> Outcome:
        """Turn a hook on (or, removing the setup, back to how it was) for the agent,
        when it is still as reviewed, through the one assignment writer. The manifest
        names only its own hooks or system hooks."""
        from cognis.core.hooks import (
            HookAgentNotFound,
            HookAssignmentChanged,
            HookError,
            write_hook_assignment,
        )
        from cognis.models.hooks import HookAssignment

        resource_id = op["resource_id"]
        want = payload["assignment"]
        if op["action"] in {"noop", "adopt"}:
            if op.get("detail") == "changed_locally":
                # The person changed it; the ledger keeps what the app last set.
                return Outcome({"resource_id": resource_id, "detail": "changed_locally"}, None)
            if not payload.get("record", True):
                return Outcome({"resource_id": resource_id}, None)
            return Outcome({"resource_id": resource_id}, self._hook_ledger(op, resource_id))
        async with self.factory() as db:
            try:
                await write_hook_assignment(
                    db,
                    self.owner,
                    payload["agent_id"],
                    payload["hook_id"],
                    None
                    if want is None
                    else HookAssignment.model_validate({"hook_id": payload["hook_id"], **want}),
                    expect=op["expect"]["assignment"],
                    by_app=True,
                )
            except HookAssignmentChanged as exc:
                raise OperationStale("The hook changed since your review.") from exc
            except HookAgentNotFound as exc:
                raise OperationStale("The agent is gone or no longer yours.") from exc
            except HookError as exc:
                raise PackageFailure(str(exc), "hook_invalid") from exc
            await self._receipt(op["index"], {"resource_id": resource_id})(db)
            # With the write, under the agent's lock: a person who turns the hook off
            # right after finds the ledger row to record the opt-out on. The ledger
            # version moves in the same transaction, like every other ledger change
            # (``_record``), so plans reviewed before it are stale; :meth:`settle`
            # finds the receipt and knows the ledger committed with it.
            configuration = await db.get(
                PackageConfigurationRow, self.configuration_id, with_for_update=True
            )
            assert configuration is not None
            if op["action"] == "delete":
                await self._ledger_delete(op)(db)
            else:
                await self._hook_ledger(op, resource_id)(db)
            configuration.ledger_version += 1
            configuration.updated_at = _now()
            await db.commit()
        return Outcome({"resource_id": resource_id, "detail": op.get("detail")}, None)

    # -- workflow -----------------------------------------------------------------------

    async def _definition(
        self, op: dict[str, Any], payload: dict[str, Any]
    ) -> tuple[dict[str, Any], dict[str, str]]:
        """The reviewed definition with derived fields and the digest tag computed now,
        and the journal heads the derived fields were read at."""
        definition = dict(payload["definition"])
        live = None
        if op["action"] == "update":
            row = await self.reader.workflow(payload["workflow_id"])
            live = dict(row.definition or {}) if row is not None else None
        heads: dict[str, str] = {}
        for pointer, spec in payload["derived"].items():
            derived = await self.reader.derive(spec, pointer_get(live, pointer))
            set_pointer(definition, pointer, derived.value)
            heads.update(derived.heads)
        prefix = payload.get("digest_tag")
        if prefix:
            definition["tags"] = [
                tag
                for tag in definition.get("tags") or []
                if not str(tag).startswith(prefix) and tag != COMPUTED_AT_APPLY
            ]
            definition["tags"] = [*definition["tags"], prefix + digest12(definition)]
        return definition, heads

    def _approvals_as_reviewed(self, op: dict[str, Any], workflow_id: str) -> Fence:
        """Check, under the locks, the approval of the schedules this plan still updates.

        An edit by a caller that may not grant takes the approval of every schedule
        that runs the workflow away in the same transaction (the plan warns so). A
        schedule this plan also updates must not lose an approval granted after
        the review that way. Lock order: plan, workflow, schedule.
        """
        reviewed = {
            later["resource_id"]: bool(later["expect"]["grants"])
            for later in self.operations[op["index"] + 1 :]
            if later["kind"] == "schedule" and "grants" in later["expect"]
        }

        async def check(db: AsyncSession) -> None:
            from cognis.store.models import Schedule
            from cognis.store.queries import get_workflow

            if not reviewed:
                return
            await get_workflow(db, workflow_id, for_update=True)
            rows = await db.execute(
                sa.select(Schedule.schedule_id, Schedule.creation_origin)
                .where(
                    Schedule.schedule_id.in_(sorted(reviewed)),
                    Schedule.workflow_id == workflow_id,
                )
                .with_for_update()
            )
            for schedule_id, origin in rows:
                if (origin in GRANTING_ORIGINS) != reviewed[schedule_id]:
                    raise OperationStale("A schedule’s approval changed since your review.")

        return check

    @staticmethod
    async def _documents_as_reviewed(db: AsyncSession, heads: dict[str, str | None]) -> None:
        """Check, holding their lineages until this transaction ends, that the app's Rich
        documents the plan leaves as they are are still at the reviewed revision (one
        reviewed without a head, in Trash, still gone): the review saw which workflows
        their actions run, and an edit or a restore since could add one this
        transaction removes."""
        from cognis.store.document_locks import lock_document_lineages
        from cognis.store.models import DeliverableRow
        from cognis.store.queries import get_deliverable_lineage_head

        if not heads:
            return
        await lock_document_lineages(db, DeliverableRow, sorted(heads), shared=True)
        for lineage, head in heads.items():
            current = await get_deliverable_lineage_head(db, lineage)
            if current is not None and current.deliverable_id != head:
                raise OperationStale("A document of this app changed since your review.")

    @staticmethod
    def _heads_unchanged(heads: dict[str, str]) -> Fence:
        """Hold the journals read for derived values and check they did not change.

        The shared lineage lock keeps a new journal revision (journal_add_check
        changing checks) from committing until this transaction does; that
        writer then reads the workflow this transaction wrote.
        """

        async def check(db: AsyncSession) -> None:
            from cognis.store.document_locks import lock_document_lineages
            from cognis.store.models import ArtifactRecordRow
            from cognis.store.queries import get_artifact_lineage_head

            if not heads:
                return
            await lock_document_lineages(db, ArtifactRecordRow, sorted(heads), shared=True)
            for lineage, head in heads.items():
                current = await get_artifact_lineage_head(db, lineage)
                if current is None or current.artifact_id != head:
                    raise DerivedChanged(lineage)

        return check

    async def _workflow(self, op: dict[str, Any], payload: dict[str, Any]) -> Outcome:
        from cognis.core.workflow_management import (
            create_user_workflow,
            delete_user_workflow,
            update_user_workflow,
        )

        workflow_id = payload["workflow_id"]
        derived = payload.get("derived") or {}
        if op["action"] in {"adopt", "noop"}:
            digest = op["expect"]["digest"]
            if op["action"] == "noop":
                # Nothing to write, but the workflow must still be this setup's alone.
                async with self.factory() as db:
                    await self._fence_and(self._workflow_unclaimed(workflow_id))(db)
                    recorded = await db.get(
                        PackageLedgerRow, (self.configuration_id, op["resource_key"])
                    )
                    current = (recorded.detail or {}).get("derived") if recorded else None
                if current == derived:
                    return Outcome({"resource_id": workflow_id, "digest": digest}, None)

                async def as_reviewed(db: AsyncSession) -> None:
                    # Same definition, derived differently now: record how under the
                    # workflow's lock, which a sync of derived fields takes too.
                    from cognis.store.queries import get_workflow

                    row = await get_workflow(db, workflow_id, for_update=True)
                    if (
                        row is None
                        or workflow_definition_digest(dict(row.definition or {})) != digest
                    ):
                        raise OperationStale("The workflow changed since your review.")

                return Outcome(
                    {"resource_id": workflow_id, "digest": digest},
                    self._both(as_reviewed, self._record_derived(op, derived)),
                )
            return Outcome(
                {"resource_id": workflow_id, "digest": digest},
                self._both(
                    self._workflow_unclaimed(workflow_id),
                    self._ledger_upsert(op, workflow_id, detail={"derived": derived}),
                ),
            )
        if op["action"] == "delete":
            if op.get("detail") != "gone":

                async def unused(db: AsyncSession) -> None:
                    from cognis.store.queries import get_workflow

                    row = await get_workflow(db, workflow_id, for_update=True)
                    if row is None or workflow_definition_digest(dict(row.definition or {})) != op[
                        "expect"
                    ].get("digest"):
                        raise OperationStale("The workflow changed since your review.")
                    reason = await workflow_in_use(
                        db,
                        self.owner,
                        workflow_id,
                        self.configuration_id,
                        frozenset(payload["after_schedules"]),
                    )
                    if reason:
                        raise OperationStale(f"The workflow is still needed: {reason}.")
                    await self._documents_as_reviewed(db, op["expect"].get("documents") or {})

                await delete_user_workflow(
                    session_factory=self.factory,
                    workflow_id=workflow_id,
                    owner_email=self.owner,
                    fence=self._fence_and(unused),
                    apply_claim=self.claim,
                )
            return Outcome({"resource_id": workflow_id}, self._ledger_delete(op))
        for attempt in range(2):
            definition, heads = await self._definition(op, payload)
            try:
                if op["action"] == "create":
                    # The insert fails when the ID exists, so the receipt commits only
                    # with the workflow this operation made.
                    row = await create_user_workflow(
                        session_factory=self.factory,
                        owner_email=self.owner,
                        # The ID checked, bound to the project and recorded, whatever the
                        # definition says.
                        payload={**definition, "workflow_id": workflow_id},
                        package_workflow=self.instance,
                        fence=self._both(
                            self._both(
                                self._workflow_receipt(op["index"], workflow_id),
                                self._bound_to_project(workflow_id),
                            ),
                            self._both(
                                self._heads_unchanged(heads),
                                self._workflow_unclaimed(workflow_id),
                            ),
                        ),
                    )
                else:
                    demotes = bool(self.agent_id) and self.creation_origin not in GRANTING_ORIGINS
                    checks = self._both(
                        self._both(
                            self._heads_unchanged(heads), self._workflow_unclaimed(workflow_id)
                        ),
                        self._record_derived(op, derived),
                    )
                    if demotes:
                        checks = self._both(checks, self._approvals_as_reviewed(op, workflow_id))
                    row = await update_user_workflow(
                        session_factory=self.factory,
                        workflow_id=workflow_id,
                        owner_email=self.owner,
                        payload={
                            # A release without a work mapping removes the old one.
                            "work": None,
                            **{
                                key: value
                                for key, value in definition.items()
                                if key != "workflow_id"
                            },
                        },
                        expected_digest=op["expect"]["digest"],
                        # An agent's edit re-derives the schedules that use it.
                        editing_agent_id=self.agent_id,
                        editor_origin=self.creation_origin if self.agent_id else None,
                        fence=self._fence_and(checks),
                        apply_claim=self.claim,
                    )
                    if demotes:
                        self.demoted.add(workflow_id)
            except DerivedChanged:
                # The checks changed after they were read: derive once more.
                if attempt:
                    raise OperationStale(
                        "The checks kept changing during setup.", "head_moved"
                    ) from None
                continue
            break
        digest = workflow_definition_digest(dict(row.definition or {}))
        return Outcome(
            {"resource_id": workflow_id, "digest": digest},
            self._ledger_upsert(op, workflow_id, digest=digest, detail={"derived": derived}),
        )

    # -- schedule -----------------------------------------------------------------------

    def _workflow_digest(self, op: dict[str, Any]) -> str | None:
        if "workflow_op" in op["expect"]:
            return str(self.results[op["expect"]["workflow_op"]]["digest"])
        expected = op["expect"].get("workflow_digest")
        return str(expected) if expected is not None else None

    def _workflow_check(self, op: dict[str, Any], workflow_id: str) -> Fence:
        """Lock the schedule's workflow and check it is the reviewed definition.

        The row lock is held until the schedule commits, so an edit of the
        workflow (which re-derives its schedules' approval under the same lock)
        either comes first and fails this check, or comes after and sees the
        schedule. Lock order: plan, workflow, schedule.
        """
        expected = self._workflow_digest(op)

        async def check(db: AsyncSession) -> None:
            from cognis.store.queries import get_workflow

            row = await get_workflow(db, workflow_id, for_update=True)
            current = workflow_definition_digest(dict(row.definition or {})) if row else None
            if current != expected:
                raise OperationStale("The workflow changed since your review.")

        return check

    async def _schedule(self, op: dict[str, Any], payload: dict[str, Any]) -> Outcome:
        from cognis.core.schedule_management import (
            create_user_schedule,
            delete_user_schedule,
            update_user_schedule,
        )
        from cognis.core.workflow_registry import WorkflowRegistry

        runtime = self.runtime
        if op["action"] in {"adopt", "noop"}:
            ledger = None if op["action"] == "noop" else self._ledger_upsert(op, op["resource_id"])
            return Outcome({"resource_id": op["resource_id"]}, ledger)
        if op["action"] == "delete":
            schedule_id = op["resource_id"]
            if op.get("detail") != "gone":

                async def as_reviewed(db: Any, row: Any) -> None:
                    # Deleted as one write on the locked row: nothing of it (such as
                    # triggers the person edited) is validated or read again.
                    if schedule_digest(row) != op["expect"].get("digest"):
                        raise OperationStale("The schedule changed since your review.")

                await delete_user_schedule(
                    session_factory=self.factory,
                    scheduler=runtime.scheduler,
                    notification_service=runtime.notification_service,
                    owner_email=self.owner,
                    schedule_id=schedule_id,
                    check=as_reviewed,
                    fence=self.fence,
                    apply_claim=self.claim,
                )
            return Outcome({"resource_id": schedule_id}, self._ledger_delete(op))
        workflow_check = self._workflow_check(op, payload["workflow_id"])
        if op["action"] == "create":
            schedule_id = schedule_identity(self.plan_id, op["index"])

            async def absent(db: AsyncSession) -> None:
                # Another schedule that fills the same place appeared since the review
                # (a published package never takes one over, so it never conflicts).
                if (
                    not self.instance
                    and await matching_schedule(db, self.owner, _match(payload)) is not None
                ):
                    raise OperationStale("A schedule that does the same job already exists.")
                # The schedule commits as this configuration's, so fire admission defers
                # even its first fire while the apply claim is held. The result's ledger
                # write below completes the row. A recreated schedule gets a new ID.
                ledger = await db.get(PackageLedgerRow, (self.configuration_id, op["resource_key"]))
                if ledger is not None:
                    ledger.resource_id = schedule_id
                    return
                db.add(
                    PackageLedgerRow(
                        configuration_id=self.configuration_id,
                        resource_key=op["resource_key"],
                        kind="schedule",
                        resource_id=schedule_id,
                        applied_at=_now(),
                    )
                )

            row = await create_user_schedule(
                session_factory=self.factory,
                scheduler=runtime.scheduler,
                workflow_registry=WorkflowRegistry(self.factory),
                owner_email=self.owner,
                payload={
                    "name": payload["name"],
                    "schedule_type": "cron",
                    "cron_expr": payload["cron_expr"],
                    "timezone": payload["timezone"],
                    "agent_id": payload["agent_id"],
                    # Absent in a plan reviewed before packages could set it.
                    "agent_profile_id": payload.get("agent_profile_id"),
                    "workflow_id": payload["workflow_id"],
                    "task_template": {
                        "title": payload["task_title"],
                        "description": payload["task_description"],
                        "vars": payload["vars"],
                        "delivery": {"mode": "preferred_channel", "target": None},
                    },
                    "enabled": payload["enabled"],
                    "precheck": payload["precheck"],
                    "allow_silent_completion": payload["allow_silent_completion"],
                    "trigger_lineages": payload["trigger_lineages"],
                },
                creation_origin=self.creation_origin,
                configured_by_agent_id=self.agent_id,
                schedule_id=schedule_id,
                project_id=payload.get("project_id"),
                fence=self._fence_and(self._both(workflow_check, absent)),
            )
            self.created[op["resource_key"]] = row.schedule_id
            return Outcome(
                {"resource_id": row.schedule_id},
                self._ledger_upsert(op, row.schedule_id, digest=schedule_digest(row)),
            )

        async def prepare(db: Any, row: Any) -> dict[str, Any]:
            if schedule_digest(row) != op["expect"].get("digest"):
                raise OperationStale("The schedule changed since your review.")
            if "grants" in op["expect"]:
                # Under the schedule's row lock: only the approval the review saw is
                # replaced. A workflow edit earlier in this apply by a caller that may
                # not grant took it away, as planned.
                expected = op["expect"]["grants"] and row.workflow_id not in self.demoted
                if (row.creation_origin in GRANTING_ORIGINS) != expected:
                    raise OperationStale("The schedule’s approval changed since your review.")
            template = dict(row.task_template or {})
            desired_template = {
                **template,
                "title": payload["task_title"],
                "description": payload["task_description"],
                "vars": payload["vars"],
            }
            wanted = {
                "name": payload["name"],
                "workflow_id": payload["workflow_id"],
                "agent_id": payload["agent_id"],
                "agent_profile_id": payload.get("agent_profile_id", row.agent_profile_id),
                "schedule_type": "cron",
                "cron_expr": payload["cron_expr"],
                "timezone": payload["timezone"],
                "enabled": payload["enabled"],
                "precheck": payload["precheck"],
                "allow_silent_completion": payload["allow_silent_completion"],
                "trigger_lineages": payload["trigger_lineages"],
                "task_template": desired_template,
                "project_id": payload["project_id"],
            }
            fields = {
                name: value
                for name, value in wanted.items()
                if (
                    list(getattr(row, name) or [])
                    if name == "trigger_lineages"
                    else getattr(row, name)
                )
                != value
            }
            if "agent_id" in fields:
                # Changing the agent alone clears the profile (write_schedule_update).
                fields["agent_profile_id"] = wanted["agent_profile_id"]
            # The caller's provenance, as manage_schedules records an edit.
            fields["creation_origin"] = self.creation_origin
            fields["configured_by_agent_id"] = self.agent_id
            return fields

        row = await update_user_schedule(
            session_factory=self.factory,
            scheduler=runtime.scheduler,
            notification_service=runtime.notification_service,
            owner_email=self.owner,
            schedule_id=op["resource_id"],
            prepare=prepare,
            fence=self._fence_and(workflow_check),
            apply_claim=self.claim,
        )
        return Outcome(
            {"resource_id": row.schedule_id, "detail": op.get("detail")},
            self._ledger_upsert(op, row.schedule_id, digest=schedule_digest(row)),
        )

    # -- package_image ------------------------------------------------------------------
    # Images are only ever created or given a new revision here, never deleted: uninstall
    # keeps them in the Library (``kept``) like the app's documents.

    def _image_ledger(
        self, op: dict[str, Any], payload: dict[str, Any], lineage: str, revision: str
    ) -> Callable[[AsyncSession], Awaitable[None]]:
        """Record an image and every revision a setup saved of it: documents may still
        show an earlier one, so nothing of the app ever forgets (or removes) it."""
        revisions = [*image_revisions(payload), revision]
        return self._ledger_upsert(
            op,
            lineage,
            digest=payload["sha256"],
            observed=revision,
            detail={"revisions": list(dict.fromkeys(revisions))},
        )

    async def _image(self, op: dict[str, Any], payload: dict[str, Any]) -> Outcome:
        from cognis.core.artifact_revisions import write_artifact_document
        from cognis.core.packages.live import owner_actor
        from cognis.models.deliverable import ArtifactRevisionError

        if op["action"] == "noop":
            return Outcome({"resource_id": payload["lineage_id"]}, None)
        if self.package_files is None:
            raise RuntimeError("package images need the package's files")
        image = PackageImageSpec(name=payload["name"], path=payload["path"])
        content, mime_type = await asyncio.to_thread(
            read_package_image, self.package_files, image, icon=bool(payload.get("icon"))
        )
        if (
            hashlib.sha256(content).hexdigest() != payload["sha256"]
            or mime_type != payload["mime_type"]
        ):
            raise OperationStale("The app’s image changed since your review.")
        supersedes = payload.get("supersedes")
        fence: Callable[[AsyncSession], Awaitable[None]] = self.fence
        if op["action"] == "update":
            expected = op["expect"]["head"]
            lineage = payload["lineage_id"]
            if supersedes not in {None, expected}:
                raise OperationStale("The picture changed since your review.")

            async def head_unchanged(db: AsyncSession) -> None:
                from cognis.store.queries import get_artifact_lineage_head

                head = await get_artifact_lineage_head(db, lineage)
                if head is None or head.artifact_id != expected:
                    raise OperationStale("The picture changed since your review.")

            fence = self._fence_and(head_unchanged)
        try:
            row, _view = await write_artifact_document(
                session_factory=self.factory,
                artifact_store=self.runtime.artifact_store,
                actor=owner_actor(self.owner),
                content=content,
                filename=image.path.removeprefix("images/"),
                mime_type=mime_type,
                kind="image",
                purpose=image_purpose(self.package_id),
                supersedes=supersedes,
                project_id=self.project_id if supersedes is None else None,
                transaction_fence=fence,
                document_id=image_identity(self.plan_id, op["index"]),
                copied_file=True,
            )
        except ArtifactRevisionError as exc:
            raise OperationStale("The picture changed since your review.") from exc
        lineage = row.lineage_id or row.artifact_id
        self.created[op["resource_key"]] = row.artifact_id
        return Outcome(
            {"resource_id": lineage, "revision": row.artifact_id},
            self._image_ledger(op, payload, lineage, row.artifact_id),
        )

    # -- rich_document ------------------------------------------------------------------

    async def _saved_images(self) -> frozenset[str]:
        """Every revision of its own pictures the setup's ledger records: the only files
        its documents may show (``publish_human_rich_document``). Images are applied
        before documents, so this plan's pictures are recorded by now."""
        async with self.factory() as db:
            details = await db.scalars(
                sa.select(PackageLedgerRow.detail).where(
                    PackageLedgerRow.configuration_id == self.configuration_id,
                    PackageLedgerRow.kind == "package_image",
                )
            )
            return frozenset(
                revision for detail in details.all() for revision in image_revisions(detail)
            )

    async def _shown_files(self, revision: str) -> frozenset[str]:
        """The files a revision of the owner's document shows (``shown_files``)."""
        from cognis.store.deliverable_storage import hydrate_deliverable_payload
        from cognis.store.queries import get_deliverable

        async with self.factory() as db:
            row = await get_deliverable(db, revision)
        if row is None or row.owner_email != self.owner:
            return frozenset()
        await hydrate_deliverable_payload(row, self.runtime.artifact_store)
        return shown_files(row.rich_payload or {})

    async def _document(self, op: dict[str, Any], payload: dict[str, Any]) -> Outcome:
        from cognis.core.deliverable_writes import publish_human_rich_document

        if op["action"] in {"adopt", "noop"}:
            ledger = None
            if op["action"] == "adopt":
                ledger = self._both(
                    self._held(payload["lineage_id"]),
                    self._ledger_upsert(
                        op,
                        payload["lineage_id"],
                        digest=canonical_hash(payload["digest_source"]),
                        observed=payload["head"],
                        detail={
                            "adopted": payload["adopted"],
                            "language": payload.get("language"),
                        },
                    ),
                )
            return Outcome({"resource_id": payload["lineage_id"]}, ledger)
        supersedes = None
        revision = deliverable_identity(self.plan_id, op["index"])
        if op["action"] == "update":
            supersedes = op["expect"]["head"]

            async def head_unchanged(db: AsyncSession) -> None:
                from cognis.store.document_locks import lock_document_lineages
                from cognis.store.queries import get_deliverable_lineage_head

                # Under the lineage lock the revision then takes, so nothing comes between.
                await lock_document_lineages(db, DeliverableRow, [payload["lineage_id"]])
                head = await get_deliverable_lineage_head(db, payload["lineage_id"])
                if head is None or head.deliverable_id != supersedes:
                    raise OperationStale("The document changed since your review.")

            fence = self._fence_and(head_unchanged)
            # A document the setup adopted, written from the app's template
            # (``_check_scope`` proved it from the ledger).
            adopted = adopted_write(op)
        else:
            adopted = False
            # The deterministic root ID is known before publication. Register
            # lineage policy inside the same fenced transaction as its mirror.
            fence = self._fence_and(
                self._ledger_upsert(
                    op,
                    revision,
                    digest=canonical_hash(payload["digest_source"]),
                    observed=revision,
                    detail={"adopted": False, "language": payload.get("language")},
                )
            )
        row = await publish_human_rich_document(
            configuration_id=self.configuration_id,
            session_factory=self.factory,
            artifact_store=self.runtime.artifact_store,
            owner_email=self.owner,
            execution_agent_id=payload["execution_agent"],
            payload=payload["document"],
            deliverable_id=revision,
            supersedes=supersedes,
            project_id=self.project_id if op["action"] == "create" else None,
            fence=fence,
            # The app's own pictures, and the files the person picked for it in the
            # reviewed config (such as a source's icon).
            own_files=await self._saved_images()
            | self.picked
            | (await self._shown_files(supersedes) if adopted and supersedes else frozenset()),
            apply_claim=self.claim,
        )
        lineage = row.lineage_id or row.deliverable_id
        if op["action"] == "create":
            self.created[op["resource_key"]] = lineage
            return Outcome({"resource_id": lineage, "revision": row.deliverable_id}, None)
        if adopted:
            # Still adopted in place: its digest is the document the app wrote.
            return Outcome(
                {"resource_id": lineage, "revision": row.deliverable_id},
                self._ledger_upsert(
                    op,
                    lineage,
                    digest=canonical_hash(payload["document"]),
                    observed=row.deliverable_id,
                    detail={IN_PLACE: True},
                ),
            )
        return Outcome(
            {"resource_id": lineage, "revision": row.deliverable_id},
            self._ledger_upsert(
                op,
                lineage,
                digest=canonical_hash(payload["digest_source"]),
                observed=row.deliverable_id,
                # The language it was rendered in; a plan re-renders it when that changes.
                detail={
                    "adopted": bool(payload.get("adopted")),
                    "language": payload.get("language"),
                },
            ),
        )

    # -- duckdb_rows --------------------------------------------------------------------

    async def _rows(self, op: dict[str, Any], payload: dict[str, Any]) -> Outcome:
        artifact = payload["artifact_id"]
        rows: dict[str, str | None] = payload["rows"]
        digest = canonical_hash(rows)
        if op["action"] in {"adopt", "noop"}:
            ledger = (
                None if op["action"] == "noop" else self._ledger_upsert(op, artifact, digest=digest)
            )
            return Outcome({"resource_id": artifact}, ledger)
        alias, table = payload["alias"], payload["table"]
        key_column, value_column = payload["key_column"], payload["value_column"]
        expected = op["expect"]["rows"]
        for attempt in range(_SQL_ATTEMPTS):
            read = await self.reader.table(
                artifact, alias, table, key_column, value_column, keys=rows
            )
            current = {name: read.values.get(name) for name in rows}
            if current != expected:
                raise OperationStale("The app’s settings changed since your review.")
            # The commit's expected head proves the values read above are still current.
            statements: list[str] = []
            params: dict[str, Any] = {}
            for number, (name, want) in enumerate(sorted(rows.items())):
                if want is None:
                    if current[name] not in (None, ""):
                        params[f"k{number}"] = name
                        statements.append(
                            f"DELETE FROM {alias}.{table} WHERE {key_column} = $k{number}"
                        )
                    continue
                if current[name] == want:
                    continue
                params[f"k{number}"], params[f"v{number}"] = name, want
                statements += [
                    f"UPDATE {alias}.{table} SET {value_column} = $v{number} "
                    f"WHERE {key_column} = $k{number}",
                    f"INSERT INTO {alias}.{table} SELECT $k{number}, $v{number} "
                    f"WHERE NOT EXISTS (SELECT 1 FROM {alias}.{table} "
                    f"WHERE {key_column} = $k{number})",
                ]
            event_sql = payload.get("event_sql") or []
            statements += [event_sql] if isinstance(event_sql, str) else event_sql
            committed = await self._sql(
                {
                    "sources": {alias: artifact},
                    "sql": statements,
                    "params": params,
                    "commit": "package: settings",
                    "expected": {alias: read.head},
                },
                f"{self.plan_id}:{op['index']}:{attempt}",
            )
            if committed is not None:
                return Outcome(
                    {"resource_id": artifact}, self._ledger_upsert(op, artifact, digest=digest)
                )
        raise OperationStale("The data kept changing while the app tried to save it.", "head_moved")


class Outcome:
    """What one operation did: its result fields and its ledger change."""

    def __init__(
        self,
        result: dict[str, Any],
        ledger: Callable[[AsyncSession], Awaitable[None]] | None,
    ) -> None:
        self.result = result
        self.ledger = ledger


def _iso() -> str:
    return _now().isoformat()


def _instant(value: datetime | None) -> str | None:
    """A stored timestamp as UTC ISO text, the same whichever database returned it."""
    if value is None:
        return None
    return (value if value.tzinfo else value.replace(tzinfo=UTC)).astimezone(UTC).isoformat()


def _has_new(value: Any) -> bool:
    return isinstance(value, dict) and "$new" in value


def failure_text(exc: Exception) -> tuple[str, str]:
    """The code and message of a failed apply that people read.

    Rich diagnostics and user-defined path segments can quote private data.
    """
    from cognis.models.deliverable import RichPayloadValidationError

    if isinstance(exc, PackageFailure | PackageError):
        return exc.code, exc.message[:500]
    if isinstance(exc, RichPayloadValidationError):
        messages = {
            "rich_binding_failed": "could not evaluate a data binding",
            "rich_options_failed": "could not load the choices for a parameter",
            "rich_source_unavailable": "cannot access a data source",
            "rich_media_not_accessible": "cannot access a media file",
            "custom_asset_unavailable": "cannot access a file of a custom view",
            "invalid_rich_action_target": "refers to an unavailable action workflow",
        }
        code = exc.reason if exc.reason in messages else "invalid_rich_document"
        message = messages.get(code, "failed validation")
        where = structural_path(exc.path)
        return code, f"The app's document {message}{f' at {where}' if where else ''}."
    return "unexpected_error", "Something went wrong while saving the changes."


def structural_path(path: str) -> str | None:
    """The structural prefix of a Rich diagnostic path, never arbitrary keys or text."""
    match = re.match(
        r"\$(?:\.(?:pages|blocks|items|children|columns|params|data_sources|actions|"
        r"metadata|viewer_identity|icon|media|ref|layout|title|type|query|rows)\b"
        r"|\[[0-9]{1,5}\])*",
        path[:160],
    )
    return match[0] if match and match[0] != "$" else None


def _adopting(op: dict[str, Any]) -> bool:
    """Whether an operation adopts an object in place, or keeps one adopted earlier."""
    return op.get("detail") == IN_PLACE and op["action"] in {"adopt", "noop"}


def _match(payload: dict[str, Any]) -> dict[str, Any]:
    """The field values that make a live schedule the one a create operation makes."""
    return {
        path: payload["vars"].get(path[5:]) if path.startswith("vars.") else payload[path]
        for path in payload["match"]
    }
