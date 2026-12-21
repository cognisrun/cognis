"""Read the live state of package resources, with the owner's own authority.

Data artifacts are read through controller ``data_sql`` as the human owner;
schedules, workflows, grants and documents through their stores. Reads hold no
transaction across each other.
"""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa

from cognis.core.artifact_revisions import ContentActor
from cognis.core.data_sql import controller_sql
from cognis.core.workflow_management import workflow_definition_digest
from cognis.store.models import (
    ArtifactRecordRow,
    DeliverableRow,
    PackageLedgerRow,
    ProjectAgentRow,
    ProjectRow,
    Schedule,
    Task,
    WorkflowRow,
)

logger = logging.getLogger(__name__)

GRANTING_ORIGINS = frozenset({"owner_configured", "owner_delegated"})
# The statuses that block a workflow edit (cognis.core.management).
_ACTIVE_TASK_STATUSES = ("queued", "ready", "running", "paused")
# Engine errors of a query that ran: the data lacks a table or column the package reads.
_SHAPE_ERROR_CLASSES = frozenset({"CatalogException", "BinderException"})
_READ_FAILED = "The app cannot open its data right now. Try again."
# Rows per page of a key/value table read, and how often a read restarts because the file
# moved between pages.
_TABLE_PAGE = 100
_TABLE_ATTEMPTS = 3


async def people_shared_with(db: Any, owner: str, kind: str, lineage: str) -> int:
    """How many other people ``owner`` shares a document or data file with (``kind``
    deliverable or artifact), read in the caller's transaction. Sharing writes lock the
    lineage, so under its lock the answer holds until commit."""
    from cognis.store.models import DocumentUserGrant

    return int(
        await db.scalar(
            sa.select(sa.func.count()).where(
                DocumentUserGrant.kind == kind,
                DocumentUserGrant.lineage_id == lineage,
                DocumentUserGrant.owner_email == owner,
                DocumentUserGrant.principal_email != owner,
                DocumentUserGrant.revoked.is_(False),
            )
        )
        or 0
    )


class PackageFailure(RuntimeError):
    """A failure people may read: a stable ``code`` and a ``message`` the package wrote.

    Never upstream text: SQL engine, guard, storage and library messages can carry
    data, so they are mapped to one of these and logged by code only.
    """

    code = "apply_failed"

    def __init__(self, message: str, code: str | None = None) -> None:
        super().__init__(message)
        self.message = message
        if code is not None:
            self.code = code


class LiveReadError(PackageFailure):
    """A live resource could not be read.

    ``data_invalid``: the data lacks what the package reads (not this package's data).
    ``data_read_failed``: reading failed for a reason that may pass.
    """

    code = "data_read_failed"


def owner_actor(owner_email: str) -> ContentActor:
    """The human owner, acting without an agent."""
    return ContentActor(owner_email, None, None, None, human=True)


def schedule_view(row: Schedule) -> dict[str, Any]:
    """The configuration fields of a schedule, as plans compare and show them."""
    template = row.task_template if isinstance(row.task_template, dict) else {}
    return {
        "schedule_id": row.schedule_id,
        "name": row.name,
        "workflow_id": row.workflow_id,
        "agent_id": row.agent_id,
        "schedule_type": row.schedule_type,
        "cron_expr": row.cron_expr,
        "timezone": row.timezone,
        "enabled": bool(row.enabled),
        "vars": dict(template.get("vars") or {}),
        "task_title": template.get("title"),
        "task_description": template.get("description"),
        "trigger_lineages": list(row.trigger_lineages or []),
        "precheck": bool(row.precheck),
        "allow_silent_completion": bool(row.allow_silent_completion),
        "project_id": row.project_id,
        "creation_origin": row.creation_origin,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


def schedule_digest(row: Schedule) -> str:
    """Digest of a schedule's configuration fields; fire bookkeeping is ignored.

    Provenance is not configuration: a workflow edit earlier in the same apply
    re-derives it (``update_user_workflow``), and the apply stamps its caller's
    on every schedule it creates or changes anyway.
    """
    value = {
        "name": row.name,
        "workflow_id": row.workflow_id,
        "agent_id": row.agent_id,
        "schedule_type": row.schedule_type,
        "cron_expr": row.cron_expr,
        "timezone": row.timezone,
        "task_template": row.task_template,
        "trigger_lineages": list(row.trigger_lineages or []),
        "precheck": bool(row.precheck),
        "allow_silent_completion": bool(row.allow_silent_completion),
        "enabled": bool(row.enabled),
        "project_id": row.project_id,
    }
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


@dataclass(frozen=True)
class Access:
    """An agent's access to a document: effective (owner, write, read, None) and the
    explicit share alone, which is all a grant can set or take back."""

    effective: str | None
    explicit: str | None


async def access_of(db: Any, row: Any, owner_email: str, agent_id: str) -> Access:
    """An agent's access to one document row."""
    from cognis.core.document_sharing import document_access

    if row.owner_agent_id == agent_id:
        return Access("owner", None)
    access = await document_access(db, row, owner_email)
    found = next((agent for agent in access.agents if agent.agent_id == agent_id), None)
    if found is None:
        return Access(None, None)
    levels = {found.explicit_permission, found.inherited_permission}
    effective = "write" if "write" in levels else "read" if "read" in levels else None
    return Access(effective, found.explicit_permission)


async def share_written_at(db: Any, owner_email: str, artifact: str, agent_id: str) -> Any:
    """When the agent's explicit share on the document was last written, or None.

    Every share change rewrites all explicit rows of the lineage
    (``replace_explicit_shares``), so this names that write: a share revoked and
    granted again later has a different value.
    """
    from cognis.core.document_sharing import owned_document
    from cognis.store.models import ArtifactGrantRow

    try:
        row = await owned_document(db, "artifact", artifact, owner_email)
    except LookupError:
        return None
    lineage = row.lineage_id or artifact
    refs = sa.select(ArtifactRecordRow.artifact_id).where(
        ArtifactRecordRow.owner_email == owner_email,
        sa.func.coalesce(ArtifactRecordRow.lineage_id, ArtifactRecordRow.artifact_id) == lineage,
    )
    return await db.scalar(
        sa.select(sa.func.min(ArtifactGrantRow.granted_at)).where(
            ArtifactGrantRow.owner_email == owner_email,
            ArtifactGrantRow.agent_id == agent_id,
            ArtifactGrantRow.source == "explicit",
            ArtifactGrantRow.content_ref.in_(refs),
        )
    )


def _uses_artifact(row: Schedule, artifact: str) -> bool:
    template = row.task_template if isinstance(row.task_template, dict) else {}
    return (template.get("vars") or {}).get("journal") == artifact or artifact in (
        row.trigger_lineages or []
    )


async def workflow_in_use(
    db: Any,
    owner_email: str,
    workflow_id: str,
    configuration_id: str,
    ignore_schedules: frozenset[str] = frozenset(),
) -> str | None:
    """Why a workflow must stay: a schedule of the owner or another configuration uses it."""
    name = await db.scalar(
        sa.select(Schedule.name)
        .where(
            Schedule.created_by == owner_email,
            Schedule.workflow_id == workflow_id,
            Schedule.schedule_id.not_in(ignore_schedules or {""}),
        )
        .order_by(Schedule.schedule_id)
        .limit(1)
    )
    if name is not None:
        return "a schedule still uses it"
    other = await db.scalar(
        sa.select(PackageLedgerRow.configuration_id)
        .where(
            PackageLedgerRow.kind == "workflow",
            PackageLedgerRow.resource_id == workflow_id,
            PackageLedgerRow.configuration_id != configuration_id,
        )
        .limit(1)
    )
    return "another setup still uses it" if other is not None else None


async def grant_in_use(
    db: Any,
    owner_email: str,
    artifact: str,
    agent_id: str,
    configuration_id: str,
    *,
    ignore_schedules: frozenset[str] = frozenset(),
    workflow_ids: list[str],
    documents: list[str],
) -> str | None:
    """Why an agent's access must stay: another configuration, a schedule of that
    agent on the artifact, a running task of it on the configuration's workflows, or
    a document of the configuration it runs."""
    from cognis.store.queries import get_deliverable_lineage_head

    other = await db.scalar(
        sa.select(PackageLedgerRow.configuration_id)
        .where(
            PackageLedgerRow.kind == "artifact_grant",
            PackageLedgerRow.resource_id == f"{artifact}:{agent_id}",
            PackageLedgerRow.configuration_id != configuration_id,
        )
        .limit(1)
    )
    if other is not None:
        return "another setup still needs it"
    for row in await db.scalars(
        sa.select(Schedule)
        .where(
            Schedule.created_by == owner_email,
            Schedule.agent_id == agent_id,
            Schedule.schedule_id.not_in(ignore_schedules or {""}),
        )
        .order_by(Schedule.schedule_id)
    ):
        if _uses_artifact(row, artifact):
            return "a schedule still needs it"
    if workflow_ids and await db.scalar(
        sa.select(sa.func.count())
        .select_from(Task)
        .where(
            Task.created_by == owner_email,
            Task.agent_id == agent_id,
            Task.workflow_id.in_(workflow_ids),
            Task.status.in_(_ACTIVE_TASK_STATUSES),
        )
    ):
        return "the agent is still working on a task"
    for lineage in documents:
        head = await get_deliverable_lineage_head(db, lineage)
        if head is not None and head.owner_agent_id == agent_id:
            return "the agent still uses a document from this setup"
    return None


def schedule_matches(row: Schedule, match: dict[str, Any]) -> bool:
    """Whether a schedule has these field values (paths such as ``vars.journal``)."""
    template = row.task_template if isinstance(row.task_template, dict) else {}
    for path, value in match.items():
        found = (
            (template.get("vars") or {}).get(path[5:])
            if path.startswith("vars.")
            else getattr(row, path)
        )
        if found != value:
            return False
    return True


async def matching_schedule(
    db: Any, owner_email: str, match: dict[str, Any], exclude: frozenset[str] = frozenset()
) -> Schedule | None:
    """One of the owner's schedules with these field values, if any."""
    query = sa.select(Schedule).where(
        Schedule.created_by == owner_email,
        Schedule.schedule_id.not_in(exclude or {""}),
    )
    for name in ("workflow_id", "agent_id"):
        if name in match:
            query = query.where(getattr(Schedule, name) == match[name])
    for row in await db.scalars(query.order_by(Schedule.schedule_id)):
        if schedule_matches(row, match):
            found: Schedule = row
            return found
    return None


@dataclass
class Derived:
    """A derived value, its warnings, and the journal heads it was read at."""

    value: Any
    warnings: list[str]
    heads: dict[str, str]


@dataclass
class TableRead:
    """Rows of a key/value table and the head revision they were read from."""

    head: str
    values: dict[str, str]


class LiveReader:
    """Live reads for one owner; caches only within one plan or one check."""

    def __init__(self, session_factory: Any, artifact_store: Any, owner_email: str) -> None:
        self.factory = session_factory
        self.store = artifact_store
        self.owner = owner_email
        self._schedules: list[Schedule] | None = None

    async def sql(
        self, sources: dict[str, str], sql: str, params: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Run one read-only query over the owner's artifacts.

        Only a query the engine ran and rejected for a missing table or column says
        the data is not what the package reads (``data_invalid``). Everything else,
        including a source that could not be loaded or staged (storage and attach
        failures look alike there), may pass when tried again.
        """
        try:
            result = await controller_sql(
                {"sources": sources, "sql": sql, **({"params": params} if params else {})},
                factory=self.factory,
                store=self.store,
                actor=owner_actor(self.owner),
            )
        except Exception as exc:
            # Storage can fail before the engine runs; its text is never shown or logged.
            self._log_failure(sources, "raised", type(exc).__name__)
            raise LiveReadError(_READ_FAILED) from exc
        value = json.loads(result.output)
        if result.is_error:
            upstream = str(value.get("code") or "unknown")
            error_class = value.get("error_class")
            self._log_failure(sources, upstream, error_class)
            if upstream == "sql_invalid_statement" and error_class in _SHAPE_ERROR_CLASSES:
                raise LiveReadError(
                    "This file does not contain the data the app needs.", "data_invalid"
                )
            raise LiveReadError(_READ_FAILED)
        return dict(value)

    @staticmethod
    def _log_failure(sources: dict[str, str], upstream: str, error_class: Any) -> None:
        logger.warning(
            "package data read failed",
            extra={
                "extra_data": {
                    "sources": sorted(sources.values()),
                    "upstream_code": upstream,
                    "error_class": error_class,
                }
            },
        )

    async def table(
        self,
        lineage: str,
        alias: str,
        table: str,
        key_column: str,
        value_column: str,
        keys: Collection[str] | None = None,
    ) -> TableRead:
        """A key/value table of a data artifact, or only the rows named in ``keys``.

        A query result has a size cap, and a table an app keeps growing (My Day's
        editions) outgrows it. So the rows are read page by page in key order, all from one
        head. A page the cap cut to nothing (one row over the cap) is an error, never an
        empty table.
        """
        names = sorted(keys) if keys is not None else None
        scope = ""
        if names is not None:
            marks = ", ".join(f"$k{n}" for n in range(len(names)))
            scope = f" AND {key_column} IN ({marks})" if names else " AND false"
        sql = (
            f"SELECT {key_column} AS k, {value_column} AS v FROM {alias}.{table} "
            f"WHERE {key_column} > $after{scope} ORDER BY {key_column} LIMIT {_TABLE_PAGE}"
        )
        for _ in range(_TABLE_ATTEMPTS):
            values: dict[str, str] = {}
            head: str | None = None
            after = ""
            while True:
                result = await self.sql(
                    {alias: lineage},
                    sql,
                    {"after": after, **{f"k{n}": name for n, name in enumerate(names or [])}},
                )
                page = result["rows"]
                if head not in (None, result["source_vector"][alias]["artifact_id"]):
                    break
                head = result["source_vector"][alias]["artifact_id"]
                if result["truncated"] and not page:
                    self._log_failure({alias: lineage}, "row_over_result_cap", None)
                    raise LiveReadError(_READ_FAILED)
                values.update({str(row["k"]): str(row["v"]) for row in page})
                if not result["truncated"] and len(page) < _TABLE_PAGE:
                    assert head is not None
                    return TableRead(head=head, values=values)
                after = str(page[-1]["k"])
        # The file kept changing between pages; a retry reads it again.
        raise LiveReadError(_READ_FAILED)

    async def check_tools(self, lineage: str) -> tuple[list[str], str]:
        """Distinct tools of the enabled checks of a journal, sorted, and the head read."""
        result = await self.sql(
            {"j": lineage},
            "SELECT to_json(list(DISTINCT tool ORDER BY tool)) AS tools "
            "FROM j.checks WHERE enabled",
        )
        raw = result["rows"][0]["tools"] if result["rows"] else None
        tools = list(json.loads(raw) if isinstance(raw, str) else (raw or []))
        return tools, str(result["source_vector"]["j"]["artifact_id"])

    async def artifact(self, ref: str) -> ArtifactRecordRow | None:
        """The live head of one of the owner's artifact lineages, by any of its revisions."""
        from cognis.store.content_liveness import artifact_live_clause
        from cognis.store.queries import get_artifact_lineage_head

        async with self.factory() as db:
            row = await db.scalar(
                sa.select(ArtifactRecordRow).where(
                    ArtifactRecordRow.artifact_id == ref,
                    ArtifactRecordRow.owner_email == self.owner,
                )
            )
            if row is None:
                return None
            head = await get_artifact_lineage_head(db, row.lineage_id or row.artifact_id)
            if head is None:
                return None
            live: ArtifactRecordRow | None = await db.scalar(
                sa.select(ArtifactRecordRow).where(
                    ArtifactRecordRow.artifact_id == head.artifact_id, artifact_live_clause()
                )
            )
            return live

    async def artifact_revision_live(self, ref: str) -> bool:
        """Whether this exact revision of one of the owner's files is still live."""
        from cognis.store.content_liveness import artifact_live_clause

        async with self.factory() as db:
            found = await db.scalar(
                sa.select(ArtifactRecordRow.artifact_id).where(
                    ArtifactRecordRow.artifact_id == ref,
                    ArtifactRecordRow.owner_email == self.owner,
                    artifact_live_clause(),
                )
            )
        return found is not None

    async def published_by_call(self, call_ids: list[str]) -> ArtifactRecordRow | None:
        """An artifact the owner published with one of these SQL call identities."""
        if not call_ids:
            return None
        async with self.factory() as db:
            row = await db.scalar(
                sa.select(ArtifactRecordRow)
                .where(
                    ArtifactRecordRow.author_email == self.owner,
                    ArtifactRecordRow.author_agent_id.is_(None),
                    ArtifactRecordRow.source_tool_call_id.in_(call_ids),
                    ArtifactRecordRow.source_anchor.startswith("data_sql:"),
                )
                .order_by(ArtifactRecordRow.created_at)
                .limit(1)
            )
        if row is None:
            return None
        return await self.artifact(row.lineage_id or row.artifact_id)

    async def people_shared_with(self, kind: str, lineage: str) -> int:
        """How many other people the owner shares a document or data file with
        (``kind`` deliverable or artifact)."""
        async with self.factory() as db:
            return await people_shared_with(db, self.owner, kind, lineage)

    async def project_name(self, project_id: str) -> str:
        """The name a project is shown by in a review."""
        async with self.factory() as db:
            name = await db.scalar(
                sa.select(ProjectRow.name).where(ProjectRow.project_id == project_id)
            )
        return name or project_id

    async def project_agent_access(self, project_id: str, agent_id: str) -> str | None:
        """What a project's agent gets on a document created in the project (write), or None."""
        async with self.factory() as db:
            found = await db.scalar(
                sa.select(ProjectAgentRow.agent_id).where(
                    ProjectAgentRow.project_id == project_id, ProjectAgentRow.agent_id == agent_id
                )
            )
        return "write" if found else None

    async def access(self, lineage: str, agent_id: str) -> Access:
        """An agent's access to one of the owner's documents."""
        from cognis.core.document_sharing import owned_document

        async with self.factory() as db:
            try:
                row = await owned_document(db, "artifact", lineage, self.owner)
            except LookupError as exc:
                raise LiveReadError("The document is not available.") from exc
            return await access_of(db, row, self.owner, agent_id)

    async def derive(self, spec: dict[str, Any], live: Any) -> Derived:
        """A named derivation from current state.

        ``check_tools``: ``builtin:data_sql`` and the sorted distinct tools of the
        journal's enabled checks, read at the journal head it reports. A check
        tool that is not a canonical ID (no ``:``) keeps the ``live`` value and warns.
        """
        if spec["derive"] != "check_tools":
            raise LiveReadError("The app could not read the settings it needs.")
        artifact = spec["artifact"]
        if not isinstance(artifact, str):
            return Derived(["builtin:data_sql"], [], {})
        tools, head = await self.check_tools(artifact)
        named = [tool for tool in tools if ":" not in tool]
        if named and live is not None:
            warning = (
                "Some journal checks use older settings. Journal will keep checking as before. "
                "Ask your agent to update those checks."
            )
            return Derived(live, [warning], {artifact: head})
        canonical = [tool for tool in tools if ":" in tool]
        return Derived(["builtin:data_sql", *canonical], [], {artifact: head})

    async def workflow(self, workflow_id: str) -> WorkflowRow | None:
        """A workflow by ID (any owner: the caller decides whether it may be used)."""
        from cognis.store.queries import get_workflow

        async with self.factory() as db:
            return await get_workflow(db, workflow_id)

    async def workflow_digest(self, workflow_id: str) -> str | None:
        """The definition digest of a workflow, or None when it does not exist."""
        row = await self.workflow(workflow_id)
        return workflow_definition_digest(dict(row.definition or {})) if row is not None else None

    async def schedules(self) -> list[Schedule]:
        """The owner's schedules, read once."""
        if self._schedules is None:
            from cognis.store.queries import list_schedules

            async with self.factory() as db:
                self._schedules = await list_schedules(db, created_by=self.owner)
        return self._schedules

    async def schedule(self, schedule_id: str) -> Schedule | None:
        """One of the owner's schedules, read fresh."""
        from cognis.store.queries import get_schedule

        async with self.factory() as db:
            row = await get_schedule(db, schedule_id)
        return row if row is not None and row.created_by == self.owner else None

    async def deliverable_head(self, lineage: str) -> DeliverableRow | None:
        """The live head of one of the owner's document lineages."""
        from cognis.store.queries import get_deliverable, get_deliverable_lineage_head

        async with self.factory() as db:
            row = await get_deliverable(db, lineage)
            if row is None or row.owner_email != self.owner:
                return None
            return await get_deliverable_lineage_head(db, row.lineage_id or row.deliverable_id)

    async def workflow_in_use(
        self, workflow_id: str, configuration_id: str, ignore_schedules: frozenset[str]
    ) -> str | None:
        """See :func:`workflow_in_use`."""
        async with self.factory() as db:
            return await workflow_in_use(
                db, self.owner, workflow_id, configuration_id, ignore_schedules
            )

    async def grant_in_use(
        self, artifact: str, agent_id: str, configuration_id: str, **options: Any
    ) -> str | None:
        """See :func:`grant_in_use`."""
        async with self.factory() as db:
            return await grant_in_use(
                db, self.owner, artifact, agent_id, configuration_id, **options
            )

    async def matching_schedule(
        self, match: dict[str, Any], exclude: frozenset[str] = frozenset()
    ) -> Schedule | None:
        """See :func:`matching_schedule`."""
        async with self.factory() as db:
            return await matching_schedule(db, self.owner, match, exclude)
