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
from collections.abc import Awaitable, Callable, Collection
from datetime import UTC, datetime
from typing import Any

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from cognis.core.data_sql import controller_sql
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
    matching_schedule,
    owner_actor,
    schedule_digest,
    share_written_at,
    workflow_in_use,
)
from cognis.core.packages.manifest import PackageImageSpec, read_package_image
from cognis.core.packages.planner import (
    canonical_hash,
    created_schedule_ids,
    deliverable_identity,
    image_identity,
    image_revisions,
    schedule_identity,
    set_pointer,
)
from cognis.core.packages.references import (
    document_paths,
    foreign_paths,
    foreign_purposes,
    image_purpose,
    written_fields,
    written_schedule,
)
from cognis.core.workflow_management import workflow_definition_digest
from cognis.core.workflow_step_scope import GRANTING_ORIGINS
from cognis.store.models import (
    PackageClaimRow,
    PackageConfigurationRow,
    PackageLedgerRow,
    PackagePlanRow,
    WorkflowRow,
)

logger = logging.getLogger(__name__)

Fence = Callable[[AsyncSession], Awaitable[None]]
_SQL_ATTEMPTS = 4


class ApplyFenced(RuntimeError):
    """This worker no longer holds the plan's claim."""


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
    ) -> None:
        self.runtime = runtime
        self.factory = runtime.session_factory
        self.plan_id = plan.plan_id
        self.owner = plan.owner_email
        # New data artifacts, documents and schedules, and workflows (bound), join it.
        self.project_id: str | None = plan.project_id
        self.package_id = plan.package_id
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
        self.primary_key = primary_key
        self.agent_id = agent_id
        self.creation_origin = creation_origin
        # The package's files, which images are saved from (``_image``).
        self.package_files = package_files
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
        if (
            op["action"] == "kept"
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
                payload["artifact_id"], payload["alias"], **payload["meta"]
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
            )
            return {"rows": {name: read.values.get(name) for name in payload["rows"]}}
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
        """Apply every operation in order; the first failure stops the plan (raises)."""
        for op in self.operations:
            index = op["index"]
            await self._record(index, {"index": index, "status": "running", "started_at": _iso()})
            outcome = await self._apply(op)
            result = {
                "index": index,
                "status": "done",
                "started_at": self.results[index]["started_at"],
                "finished_at": _iso(),
                **outcome.result,
            }
            await self._record(index, result, outcome.ledger)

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
        self, op: dict[str, Any], receipt: dict[str, Any]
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
            await self._ledger_upsert(op, workflow_id, digest=digest)(db)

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
            return payload["workflow_id"], self._unreplaced_workflow(op, receipt)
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
        handler = {
            "duckdb_artifact": self._artifact,
            "artifact_grant": self._grant,
            "workflow": self._workflow,
            "schedule": self._schedule,
            "rich_document": self._document,
            "duckdb_rows": self._rows,
            "package_image": self._image,
        }[op["kind"]]
        if op["action"] == "kept":
            detached = op.get("detail") in {"detached", "in_use"}
            return Outcome(
                {"resource_id": op["resource_id"], "detail": op.get("detail")},
                self._ledger_delete(op) if detached else None,
            )
        payload = substitute(op["payload"], self.created)
        if self.instance:
            await self._check_scope(op, payload)
        return await handler(op, payload)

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
                workflows.add(payload["workflow_id"])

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
            | {resource_id for held, resource_id in ledger.values() if held == "rich_document"}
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
        if kind == "duckdb_rows":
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
        elif action == "create":
            allowed = True
        elif kind == "duckdb_artifact":
            allowed = recorded_as(payload["artifact_id"])
        else:
            allowed = recorded_as(payload["lineage_id"])
        if allowed and action in {"create", "update"}:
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
    ) -> Any:
        result = await controller_sql(
            arguments,
            factory=self.factory,
            store=self.runtime.artifact_store,
            actor=owner_actor(self.owner),
            call_id=call_id,
            fence=self._fence_and(check) if check else self.fence,
            project_id=project_id,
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
                    }
                },
            )
            if upstream in _SQL_REJECTED:
                raise PackageFailure(
                    "The change did not pass the app’s data checks.", "data_rejected"
                )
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
    ) -> None:
        """Run stale maintain SQL and store its digests, in one commit on the current head."""
        for attempt in range(_SQL_ATTEMPTS):
            read = await self.reader.table(lineage, alias, **meta)
            if expected is not None and any(
                read.values.get(name) != value for name, value in expected.items()
            ):
                raise OperationStale("The way the app updates its data changed since your review.")
            statements: list[str] = []
            params: dict[str, Any] = {}
            for number, step in enumerate(steps):
                statements += step["sql"]
                params[f"k{number}"], params[f"v{number}"] = step["digest_row"], step["digest"]
                statements += [
                    f"UPDATE {alias}.{meta['table']} SET {meta['value_column']} = $v{number} "
                    f"WHERE {meta['key_column']} = $k{number}",
                    f"INSERT INTO {alias}.{meta['table']} SELECT $k{number}, $v{number} "
                    f"WHERE NOT EXISTS (SELECT 1 FROM {alias}.{meta['table']} "
                    f"WHERE {meta['key_column']} = $k{number})",
                ]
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

    async def _artifact(self, op: dict[str, Any], payload: dict[str, Any]) -> Outcome:
        if op["action"] in {"adopt", "noop"}:
            lineage = payload["artifact_id"]
        elif op["action"] == "create":
            created = await self._sql(
                {
                    "sql": payload["create_sql"],
                    "params": payload["create_params"],
                    "save_as": {"format": "duckdb"},
                },
                f"{self.plan_id}:{op['index']}",
                project_id=self.project_id,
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
            )
        ledger = None
        if op["action"] != "noop":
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
        if op["action"] in {"adopt", "noop"}:
            digest = op["expect"]["digest"]
            if op["action"] == "noop":
                # Nothing to write, but the workflow must still be this setup's alone.
                async with self.factory() as db:
                    await self._fence_and(self._workflow_unclaimed(workflow_id))(db)
                return Outcome({"resource_id": workflow_id, "digest": digest}, None)
            return Outcome(
                {"resource_id": workflow_id, "digest": digest},
                self._both(
                    self._workflow_unclaimed(workflow_id), self._ledger_upsert(op, workflow_id)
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
                        self._heads_unchanged(heads), self._workflow_unclaimed(workflow_id)
                    )
                    if demotes:
                        checks = self._both(checks, self._approvals_as_reviewed(op, workflow_id))
                    row = await update_user_workflow(
                        session_factory=self.factory,
                        workflow_id=workflow_id,
                        owner_email=self.owner,
                        payload={
                            key: value for key, value in definition.items() if key != "workflow_id"
                        },
                        expected_digest=op["expect"]["digest"],
                        # An agent's edit re-derives the schedules that use it.
                        editing_agent_id=self.agent_id,
                        editor_origin=self.creation_origin if self.agent_id else None,
                        fence=self._fence_and(checks),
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
            self._ledger_upsert(op, workflow_id, digest=digest),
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

    async def _document(self, op: dict[str, Any], payload: dict[str, Any]) -> Outcome:
        from cognis.core.deliverable_writes import publish_human_rich_document

        if op["action"] in {"adopt", "noop"}:
            ledger = None
            if op["action"] == "adopt":
                ledger = self._ledger_upsert(
                    op,
                    payload["lineage_id"],
                    digest=canonical_hash(payload["digest_source"]),
                    observed=payload["head"],
                    detail={"adopted": payload["adopted"], "language": payload.get("language")},
                )
            return Outcome({"resource_id": payload["lineage_id"]}, ledger)
        supersedes = None
        if op["action"] == "update":
            supersedes = op["expect"]["head"]

            async def head_unchanged(db: AsyncSession) -> None:
                from cognis.store.queries import get_deliverable_lineage_head

                head = await get_deliverable_lineage_head(db, payload["lineage_id"])
                if head is None or head.deliverable_id != supersedes:
                    raise OperationStale("The document changed since your review.")

            fence = self._fence_and(head_unchanged)
        else:
            fence = self.fence
        row = await publish_human_rich_document(
            session_factory=self.factory,
            artifact_store=self.runtime.artifact_store,
            owner_email=self.owner,
            execution_agent_id=payload["execution_agent"],
            payload=payload["document"],
            deliverable_id=deliverable_identity(self.plan_id, op["index"]),
            supersedes=supersedes,
            project_id=self.project_id if op["action"] == "create" else None,
            fence=fence,
            own_files=await self._saved_images(),
        )
        lineage = row.lineage_id or row.deliverable_id
        if op["action"] == "create":
            self.created[op["resource_key"]] = lineage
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
            read = await self.reader.table(artifact, alias, table, key_column, value_column)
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
            if payload.get("event_sql"):
                statements.append(payload["event_sql"])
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


def _match(payload: dict[str, Any]) -> dict[str, Any]:
    """The field values that make a live schedule the one a create operation makes."""
    return {
        path: payload["vars"].get(path[5:]) if path.startswith("vars.") else payload[path]
        for path in payload["match"]
    }
