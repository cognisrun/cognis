"""Whether a configuration works, computed when it is read (docs/specs/packages.md, Health).

Nothing is stored and nothing runs in the background. A check compares each
configuration's ledger with the live resources, with the schedule state its
last applied plan wanted, and with the latest task of each managed schedule.
A batch of configurations costs the same few queries as one.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import sqlalchemy as sa

from cognis.api.package_models import (
    PackageHealth,
    PackageHealthCode,
    PackageHealthIssue,
    PackageHealthSeverity,
    PackageHealthStatus,
)
from cognis.core.packages.adoption import IN_PLACE, in_place
from cognis.core.packages.manifest import ArtifactGrantSpec, LoadedPackage
from cognis.core.packages.planner import _PERMISSION_RANK
from cognis.core.workflow_step_scope import GRANTING_ORIGINS
from cognis.store.content_liveness import artifact_live_clause, deliverable_live_clause
from cognis.store.models import (
    Agent,
    ArtifactGrantRow,
    ArtifactRecordRow,
    DeliverableRow,
    PackageConfigurationRow,
    PackageLedgerRow,
    PackagePlanRow,
    ProjectAgentRow,
    Schedule,
    Task,
    WorkflowRow,
)

APPLY_FAILED = "The last change did not finish. Review the changes again to fix the setup."
MISSING = {
    "workflow": "A workflow is missing. Review the setup to replace it.",
    "schedule": "A schedule is missing. Review the setup to replace it.",
    "duckdb_artifact": "The app’s data file is missing. Check Trash to restore it.",
    "data_artifact": "The app’s data file is missing. Check Trash to restore it.",
    "duckdb_rows": "The file with the app’s settings is missing. Check Trash to restore it.",
    "rich_document": "An app document is missing. Restore it from Trash or review the setup.",
    "artifact_grant": "An agent lost access to the app’s data. Review the setup to restore access.",
    "package_image": "A picture the app shows is missing. Restore it from Trash or review the setup.",
}
SCHEDULE_DISABLED = "A schedule is off. Open it to turn it back on."
TASK_FAILED = "The last scheduled run failed. Open it to see what happened."
TASK_WAITING = "The last scheduled run is waiting. Open it to answer or approve."
_ISSUE_TITLES: dict[PackageHealthCode, str] = {
    "apply_failed": "Changes didn’t finish",
    "resource_missing": "Something the app needs is missing",
    "schedule_disabled": "Schedule turned off",
    "needs_owner_approval": "This app needs the owner's approval",
    "task_failed": "Scheduled run failed",
    "task_waiting": "Scheduled run needs a reply",
}


@dataclass(frozen=True)
class Finding:
    """One issue before it is named for a reader."""

    severity: PackageHealthSeverity
    code: PackageHealthCode
    message: str
    resource_key: str | None = None
    schedule_id: str | None = None
    task_id: str | None = None


def health_status(findings: list[Finding]) -> PackageHealthStatus:
    """The worst severity, or ok."""
    severities = {item.severity for item in findings}
    return "error" if "error" in severities else "warning" if severities else "ok"


def package_health(findings: list[Finding]) -> PackageHealth:
    """The findings with plain-language titles."""
    return PackageHealth(
        status=health_status(findings),
        issues=[
            PackageHealthIssue(
                severity=item.severity,
                code=item.code,
                title=_ISSUE_TITLES[item.code],
                message=item.message,
                resource_key=item.resource_key,
                schedule_id=item.schedule_id,
                task_id=item.task_id,
            )
            for item in findings
        ],
    )


def incident_token(findings: Sequence[Finding]) -> str:
    """Names the current set of issues: first 32 hex of the sha256 of its sorted ``code:resource_key`` pairs."""
    pairs = sorted(f"{item.code}:{item.resource_key or ''}" for item in findings)
    return hashlib.sha256("\n".join(pairs).encode()).hexdigest()[:32]


def grant_permissions(package: LoadedPackage | None) -> dict[str, str]:
    """The permission a package's manifest gives each grant resource, by resource key."""
    return {
        spec.key: spec.permission
        for spec in (package.manifest.resources if package else [])
        if isinstance(spec, ArtifactGrantSpec)
    }


async def configuration_health(
    db: Any, configurations: Sequence[tuple[PackageConfigurationRow, LoadedPackage | None]]
) -> dict[str, list[Finding]]:
    """The findings of configurations, reading their ledgers in one query."""
    ids = [row.configuration_id for row, _ in configurations]
    ledgers: dict[str, dict[str, PackageLedgerRow]] = {key: {} for key in ids}
    if ids:
        for item in await db.scalars(
            sa.select(PackageLedgerRow).where(PackageLedgerRow.configuration_id.in_(ids))
        ):
            ledgers[item.configuration_id][item.resource_key] = item
    return await check_health(
        db,
        [
            (row, ledgers[row.configuration_id], grant_permissions(package))
            for row, package in configurations
        ],
    )


async def check_health(
    db: Any,
    configurations: Sequence[
        tuple[PackageConfigurationRow, dict[str, PackageLedgerRow], Mapping[str, str]]
    ],
) -> dict[str, list[Finding]]:
    """The findings of each configuration, errors first, by configuration ID.

    Each configuration comes with its ledger and the permission its package's
    manifest gives each grant resource (by resource key, as the planner compares).
    Resources are read as their configuration's owner, so the queries repeat once
    per distinct owner (a project's apps can have several).
    """
    by_owner: dict[str, list[Any]] = {}
    for item in configurations:
        by_owner.setdefault(item[0].owner_email, []).append(item)
    results: dict[str, list[Finding]] = {}
    for owner, group in by_owner.items():
        results.update(await _check_owner_health(db, owner, group))
    return results


async def _check_owner_health(
    db: Any,
    owner: str,
    configurations: Sequence[
        tuple[PackageConfigurationRow, dict[str, PackageLedgerRow], Mapping[str, str]]
    ],
) -> dict[str, list[Finding]]:
    entries = [item for _, ledger, _ in configurations for item in ledger.values()]

    def ids(*kinds: str) -> list[str]:
        return sorted({item.resource_id for item in entries if item.kind in kinds})

    workflows = await _found(
        db,
        ids("workflow"),
        lambda found: sa.select(WorkflowRow.workflow_id).where(
            WorkflowRow.workflow_id.in_(found), WorkflowRow.owner_email == owner
        ),
    )
    schedules: dict[str, tuple[bool, str | None]] = {}
    if schedule_ids := ids("schedule"):
        schedules = {
            schedule_id: (bool(value), origin)
            for schedule_id, value, origin in await db.execute(
                sa.select(Schedule.schedule_id, Schedule.enabled, Schedule.creation_origin).where(
                    Schedule.schedule_id.in_(schedule_ids), Schedule.created_by == owner
                )
            )
        }
    artifact = sa.func.coalesce(ArtifactRecordRow.lineage_id, ArtifactRecordRow.artifact_id)
    data_files = await _found(
        db,
        ids("duckdb_artifact", "duckdb_rows", "package_image", "data_artifact"),
        lambda found: (
            sa.select(artifact)
            .where(
                artifact.in_(found), ArtifactRecordRow.owner_email == owner, artifact_live_clause()
            )
            .distinct()
        ),
    )
    document = sa.func.coalesce(DeliverableRow.lineage_id, DeliverableRow.deliverable_id)
    documents = await _found(
        db,
        ids("rich_document"),
        lambda found: (
            sa.select(document)
            .where(
                document.in_(found), DeliverableRow.owner_email == owner, deliverable_live_clause()
            )
            .distinct()
        ),
    )
    access = await _access(db, owner, ids("artifact_grant"))
    wanted = await _wanted_enabled(
        db, owner, [row.configuration_id for row, _, _ in configurations]
    )
    tasks = await _latest_tasks(db, owner, list(schedules))
    alive = {
        "workflow": workflows,
        "schedule": set(schedules),
        "duckdb_artifact": data_files,
        "data_artifact": data_files,
        "duckdb_rows": data_files,
        "rich_document": documents,
        "package_image": data_files,
    }

    results: dict[str, list[Finding]] = {}
    for row, ledger, permissions in configurations:
        found: list[Finding] = []
        if row.status == "needs_attention":
            found.append(Finding("error", "apply_failed", APPLY_FAILED))
        missing_files = {
            item.resource_id
            for item in ledger.values()
            if item.kind == "duckdb_artifact" and item.resource_id not in data_files
        }
        for key, item in sorted(ledger.items()):
            schedule_id = item.resource_id if item.kind == "schedule" else None
            if item.kind == "artifact_grant":
                # The access the planner requires; a package no longer installed: any.
                needed = permissions.get(key.split("[", 1)[0], "read")
                present = access.get(item.resource_id, 0) >= _PERMISSION_RANK[needed]
            else:
                present = item.resource_id in alive[item.kind]
            if not present:
                # A missing data file of this configuration reports its rows and grants too.
                if _data_file(item) not in missing_files:
                    found.append(
                        Finding("error", "resource_missing", MISSING[item.kind], key, schedule_id)
                    )
                continue
            if schedule_id is None:
                continue
            enabled, origin = schedules[schedule_id]
            # A schedule the app adopted keeps its own approval: the app neither set it
            # up nor can restore it (the Schedules page does).
            if origin not in GRANTING_ORIGINS and not in_place(item.detail):
                found.append(
                    Finding(
                        "error",
                        "needs_owner_approval",
                        "Set up by an agent. Approve it to let its schedules run.",
                        key,
                        schedule_id,
                    )
                )
            if not enabled and wanted.get((row.configuration_id, key)):
                found.append(
                    Finding("warning", "schedule_disabled", SCHEDULE_DISABLED, key, schedule_id)
                )
            task_id, status = tasks.get(schedule_id, (None, None))
            if status == "failed":
                found.append(
                    Finding("error", "task_failed", TASK_FAILED, key, schedule_id, task_id)
                )
            elif status == "paused":
                found.append(
                    Finding("warning", "task_waiting", TASK_WAITING, key, schedule_id, task_id)
                )
        results[row.configuration_id] = sorted(found, key=lambda item: item.severity != "error")
    return results


def _data_file(item: PackageLedgerRow) -> str | None:
    """The data file a resource lives in or opens, for rows and grants."""
    if item.kind == "duckdb_rows":
        return item.resource_id
    if item.kind == "artifact_grant":
        return item.resource_id.rsplit(":", 1)[0]
    return None


async def _found(db: Any, values: list[str], query: Any) -> set[str]:
    """The values the query finds among ``values``; no query for none."""
    return set(await db.scalars(query(values))) if values else set()


async def _access(db: Any, owner: str, grants: list[str]) -> dict[str, int]:
    """The rank of each grant's (``artifact:agent``) access, as ``access_of`` decides it.

    For the exact revision the grant names: the file's own agent owns it; any other
    agent must be an active agent of the owner and has the higher of its explicit
    share and its inherited access (write as an agent of the file's project, read
    through a share of another source). A file that is gone gives no access.
    """
    if not grants:
        return {}
    pairs = {grant: tuple(grant.rsplit(":", 1)) for grant in grants}
    refs = sorted({artifact for artifact, _ in pairs.values()})
    agents = sorted({agent for _, agent in pairs.values()})
    files = {
        artifact_id: (owner_agent, project)
        for artifact_id, owner_agent, project in await db.execute(
            sa.select(
                ArtifactRecordRow.artifact_id,
                ArtifactRecordRow.owner_agent_id,
                ArtifactRecordRow.project_id,
            ).where(
                ArtifactRecordRow.artifact_id.in_(refs),
                ArtifactRecordRow.owner_email == owner,
                artifact_live_clause(),
            )
        )
    }
    active = set(
        await db.scalars(
            sa.select(Agent.agent_id).where(
                Agent.owner_email == owner,
                Agent.status == "active",
                ~Agent.agent_id.startswith("system:"),
                Agent.agent_id.in_(agents),
            )
        )
    )
    shares: dict[tuple[str, str], dict[str, str]] = {}
    for ref, agent, source, permission in await db.execute(
        sa.select(
            ArtifactGrantRow.content_ref,
            ArtifactGrantRow.agent_id,
            ArtifactGrantRow.source,
            ArtifactGrantRow.permission,
        ).where(
            ArtifactGrantRow.owner_email == owner,
            ArtifactGrantRow.content_ref.in_(refs),
            ArtifactGrantRow.agent_id.in_(agents),
        )
    ):
        shares.setdefault((ref, agent), {})[source] = permission
    projects = sorted({project for _, project in files.values() if project})
    members: set[tuple[str, str]] = set()
    if projects:
        members = {
            (project, agent)
            for project, agent in await db.execute(
                sa.select(ProjectAgentRow.project_id, ProjectAgentRow.agent_id).where(
                    ProjectAgentRow.project_id.in_(projects), ProjectAgentRow.agent_id.in_(agents)
                )
            )
        }
    ranks: dict[str, int] = {}
    for grant, (artifact, agent) in pairs.items():
        if artifact not in files:
            continue
        owner_agent, project = files[artifact]
        if owner_agent == agent:
            ranks[grant] = _PERMISSION_RANK["owner"]
            continue
        if agent not in active:
            continue
        sources = shares.get((artifact, agent), {})
        levels = {sources.get("explicit")}
        if (project, agent) in members:
            levels.add("write")
        elif set(sources) - {"explicit"}:
            levels.add("read")
        ranks[grant] = max(_PERMISSION_RANK[level] for level in levels)
    return ranks


async def _wanted_enabled(
    db: Any, owner: str, configuration_ids: list[str]
) -> dict[tuple[str, str], bool]:
    """Whether each managed schedule should run, by (configuration, resource key).

    The plan applied last computed the schedules from the configuration's current
    config (a configuration's config changes only when a plan applies). Applies of
    one configuration hold its claim one at a time and renew ``claimed_at`` only
    while they hold it, so the newest ``claimed_at`` is the plan applied last, not
    the plan computed last.
    """
    if not configuration_ids:
        return {}
    latest = (
        sa.select(
            PackagePlanRow.configuration_id, sa.func.max(PackagePlanRow.claimed_at).label("at")
        )
        .where(
            PackagePlanRow.owner_email == owner,
            PackagePlanRow.configuration_id.in_(configuration_ids),
            PackagePlanRow.status == "applied",
        )
        .group_by(PackagePlanRow.configuration_id)
        .subquery()
    )
    plans = await db.execute(
        sa.select(PackagePlanRow.configuration_id, PackagePlanRow.operations).join(
            latest,
            sa.and_(
                PackagePlanRow.configuration_id == latest.c.configuration_id,
                PackagePlanRow.claimed_at == latest.c.at,
                PackagePlanRow.status == "applied",
            ),
        )
    )
    return {
        (configuration_id, op["resource_key"]): bool(op["payload"]["enabled"])
        for configuration_id, operations in plans
        for op in operations
        # The schedules the plan wanted to exist, with their desired state. One adopted
        # in place is as its owner keeps it: the app wants no state of it.
        if op["kind"] == "schedule"
        and op["action"] in {"create", "update", "adopt", "noop"}
        and op.get("detail") != IN_PLACE
    }


async def _latest_tasks(db: Any, owner: str, schedule_ids: list[str]) -> dict[str, tuple[str, str]]:
    """The newest task of each schedule: its ID and status, by schedule ID."""
    if not schedule_ids:
        return {}
    latest = (
        sa.select(Task.source_ref, sa.func.max(Task.created_at).label("at"))
        .where(
            Task.created_by == owner,
            Task.source_type == "scheduler",
            Task.source_ref.in_(schedule_ids),
        )
        .group_by(Task.source_ref)
        .subquery()
    )
    rows = await db.execute(
        sa.select(Task.source_ref, Task.task_id, Task.status)
        .join(
            latest,
            sa.and_(Task.source_ref == latest.c.source_ref, Task.created_at == latest.c.at),
        )
        .where(Task.created_by == owner, Task.source_type == "scheduler")
        .order_by(Task.task_id)
    )
    return {str(ref): (task_id, status) for ref, task_id, status in rows}
