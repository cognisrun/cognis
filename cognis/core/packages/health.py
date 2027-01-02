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
from datetime import datetime
from typing import Any

import sqlalchemy as sa

from cognis.api.package_models import (
    PackageHealth,
    PackageHealthCode,
    PackageHealthIssue,
    PackageHealthSeverity,
    PackageHealthStatus,
)
from cognis.core.agent_profiles import resolve_agent_profile
from cognis.core.packages.adoption import IN_PLACE, in_place
from cognis.core.packages.config_schema import chosen_profiles
from cognis.core.packages.manifest import ArtifactGrantSpec, LoadedPackage
from cognis.core.packages.ownership import LEDGER_KINDS
from cognis.core.packages.planner import _PERMISSION_RANK
from cognis.core.workflow_step_scope import GRANTING_ORIGINS
from cognis.models.agent import AgentDefinition
from cognis.models.task import task_input_result_data
from cognis.ownership import SYSTEM_USER_EMAIL
from cognis.store.content_liveness import artifact_live_clause, deliverable_live_clause
from cognis.store.hook_opt_outs import hook_opt_outs
from cognis.store.models import (
    Agent,
    AgentHookAssignmentRow,
    ArtifactGrantRow,
    ArtifactRecordRow,
    ChannelAccountRow,
    DeliverableRow,
    InferenceRoute,
    MCPServerRow,
    PackageConfigurationRow,
    PackageLedgerRow,
    PackagePlanRow,
    ProjectAgentRow,
    Schedule,
    Task,
    WorkflowRow,
)

APPLY_FAILED = "The last change did not finish. Review the changes again to fix the setup."
RETRY_UPDATE = "Review the changes again to retry it; only what did not apply is left."
MISSING = {
    "workflow": "A workflow is missing. Review the setup to replace it.",
    "schedule": "A schedule is missing. Review the setup to replace it.",
    "duckdb_artifact": "The app’s data file is missing. Check Trash to restore it.",
    "data_artifact": "The app’s data file is missing. Check Trash to restore it.",
    "duckdb_rows": "The file with the app’s settings is missing. Check Trash to restore it.",
    "rich_document": "An app document is missing. Restore it from Trash or review the setup.",
    "artifact_grant": "An agent lost access to the app’s data. Review the setup to restore access.",
    "package_image": "A picture the app shows is missing. Restore it from Trash or review the setup.",
    "agent": "The agent is gone or turned off. Review the setup to make it again.",
    "hook_assignment": "A hook is no longer set for an agent. Review the setup to turn it on.",
    "mcp_server": "The connection's MCP server is missing. Review the setup to add it again.",
    "channel_account": "The channel account is missing. Review the setup to add it again.",
}
HOOK_OFF = "A hook the app turned on is off. Turn it on in the agent's settings."
GRADE_UNAVAILABLE = (
    "A profile of the agent uses a model grade this Cognis has no model for. "
    "Set up the grade under Models or choose a model in the agent's settings."
)
SCHEDULE_DISABLED = "A schedule is off. Open it to turn it back on."
TASK_FAILED = "The last scheduled run failed. Open it to see what happened."
CHECK_FAILED = (
    "Its scheduled runs keep failing before they start, so its work is not done. "
    "Open the schedule to see why."
)
PROFILE_MISSING = (
    "The profile chosen for some of the app’s work is gone or turned off, so the agent’s own "
    "setting is used. Choose another in the app’s settings."
)
TASK_WAITING = "The last scheduled run is waiting. Open it to answer or approve."
_ISSUE_TITLES: dict[PackageHealthCode, str] = {
    "apply_failed": "Changes didn’t finish",
    "resource_missing": "Something the app needs is missing",
    "schedule_disabled": "Schedule turned off",
    "needs_owner_approval": "This app needs the owner's approval",
    "task_failed": "Scheduled run failed",
    "task_waiting": "Scheduled run needs a reply",
    "data_stale": "Some data is out of date",
    "profile_missing": "A chosen profile is not available",
    "hook_off": "A hook is turned off",
    "grade_unavailable": "A model grade has no model",
    "integration_check_failed": "The connection doesn't work",
    "integration_needs_authorization": "The connection needs you to sign in",
    "integration_unchecked": "The connection hasn't been checked yet",
    "requirement_missing": "A connection the app uses is gone",
    "requirement_unhealthy": "A connection the app uses doesn't work",
}
# By the check's error code; fixed text, never what a service answered.
_CHECK_MESSAGES = {
    "server_missing": "Its MCP server is gone. Review the setup to add it again.",
    "server_unassigned": "No executor carries its MCP server. Review the setup.",
    "executor_offline": "The executor that connects it is offline. Start it again.",
    "server_not_loaded": "The executor hasn't loaded its MCP server yet. Check again shortly.",
    "server_unavailable": "Its MCP server doesn't answer. Check that the service is reachable.",
    "tools_missing": "Its MCP server doesn't offer the tools this connection needs.",
    "channel_missing": "Its channel account is gone. Review the setup to add it again.",
    "channel_disabled": "Its channel account is turned off.",
    "channel_not_connected": "Its channel account isn't connected. Check its credentials.",
    "server_unreachable": "Its MCP server can't be reached. Check the service's address.",
    "destination_refused": (
        "Its MCP server's address is private or not HTTPS, so the controller won't connect to it."
    ),
    "redirect_refused": (
        "Its MCP server sends the controller to another address, which it doesn't follow. "
        "Use the server's final address."
    ),
    "sign_in_refresh_failed": (
        "The service's sign-in provider didn't renew the sign-in. Check again shortly."
    ),
}
CHECK_NEEDS_AUTHORIZATION = "Sign in to the service again so your agents can use it."
CHECK_PENDING = "Run its check to see whether it works."
REQUIREMENT_MISSING = (
    "The connection chosen for {capability} is gone or no longer does what the app needs. "
    "Choose another one in the app's settings."
)
REQUIREMENT_UNHEALTHY = "{title}, which the app uses for {capability}, doesn't work. Open it."


@dataclass(frozen=True)
class DataAge:
    """One thing an app keeps reading: when it was read, and from when that is too long ago."""

    label: str
    since: str
    stale_at: datetime | None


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


def data_ages(rows: Sequence[Mapping[str, Any]]) -> list[DataAge]:
    """The rows of an app's health query (``DataHealthSpec``); ``ValueError`` for any other
    answer, so one app's query cannot break the health of the others."""
    ages = []
    for row in rows:
        if not row.get("label") or not row.get("since") or "stale_at" not in row:
            raise ValueError("health rows need label, since and stale_at")
        stale_at = None
        if row["stale_at"] is not None:
            stale_at = datetime.fromisoformat(str(row["stale_at"]))
            if stale_at.tzinfo is None:
                raise ValueError("stale_at needs a time zone")
        ages.append(DataAge(str(row["label"])[:200], str(row["since"])[:40], stale_at))
    return ages


def stale_data(resource_key: str, ages: Sequence[DataAge], now: datetime) -> list[Finding]:
    """The finding for what the app has not read for too long."""
    late = [f"{a.label} (since {a.since})" for a in ages if a.stale_at and a.stale_at <= now]
    if not late:
        return []
    return [Finding("warning", "data_stale", f"Not read: {', '.join(late)}.", resource_key)]


def check_issue(status: str, error_code: str | None) -> tuple[PackageHealthCode, str, str]:
    """A failed check's health code, title and message (fixed text, never a service answer)."""
    if status == "needs_authorization":
        code: PackageHealthCode = "integration_needs_authorization"
        return code, _ISSUE_TITLES[code], CHECK_NEEDS_AUTHORIZATION
    code = "integration_check_failed"
    return code, _ISSUE_TITLES[code], _CHECK_MESSAGES.get(error_code or "", "Its check failed.")


def check_findings(package: LoadedPackage | None, stored: Sequence[Any]) -> list[Finding]:
    """The findings of an integration's checks from their stored latest results."""
    integration = package.manifest.integration if package is not None else None
    if integration is None:
        return []
    by_key = {item.check_key: item for item in stored}
    found = []
    for check in integration.checks:
        result = by_key.get(check.key)
        if result is None:
            found.append(Finding("warning", "integration_unchecked", CHECK_PENDING, check.resource))
        elif result.status != "ok":
            code, _, message = check_issue(result.status, result.error_code)
            found.append(Finding("error", code, message, check.resource))
    return found


def grant_permissions(package: LoadedPackage | None) -> dict[str, str]:
    """The permission a package's manifest gives each grant resource, by resource key."""
    return {
        spec.key: spec.permission
        for spec in (package.manifest.resources if package else [])
        if isinstance(spec, ArtifactGrantSpec)
    }


def agent_has_profile(agent: Agent, profile_id: str) -> bool:
    """Whether the agent can run with this profile now."""
    from cognis.api.serializers import agent_to_response

    definition = AgentDefinition.model_validate(agent_to_response(agent).model_dump())
    try:
        resolve_agent_profile(definition, profile_id)
    except ValueError:
        return False
    return True


async def _missing_profiles(
    db: Any, configurations: Sequence[tuple[PackageConfigurationRow, LoadedPackage | None]]
) -> set[str]:
    """The configurations that name a profile their agent no longer has."""
    chosen = {
        row.configuration_id: chosen_profiles(package.manifest.config_schema, row.config)
        for row, package in configurations
        if package is not None
    }
    wanted = {found.agent for items in chosen.values() for found in items if found.agent}
    if not wanted:
        return set()
    agents = {
        agent.agent_id: agent
        for agent in await db.scalars(sa.select(Agent).where(Agent.agent_id.in_(sorted(wanted))))
    }
    return {
        configuration_id
        for configuration_id, items in chosen.items()
        for found in items
        if found.agent in agents and not agent_has_profile(agents[found.agent], found.value)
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
    return await check_health(db, configurations, ledgers)


async def check_health(
    db: Any,
    configurations: Sequence[tuple[PackageConfigurationRow, LoadedPackage | None]],
    ledgers: Mapping[str, dict[str, PackageLedgerRow]],
) -> dict[str, list[Finding]]:
    """The findings of each configuration, errors first, by configuration ID.

    Each configuration comes with its package, whose manifest gives the permission of
    each grant resource (by resource key, as the planner compares) and names the
    profiles its settings choose, and with its ledger.
    Resources are read as their configuration's owner, so the queries repeat once
    per distinct owner (a project's apps can have several).
    """
    by_owner: dict[str, list[Any]] = {}
    for row, package in configurations:
        by_owner.setdefault(row.owner_email, []).append(
            (row, ledgers[row.configuration_id], grant_permissions(package))
        )
    results: dict[str, list[Finding]] = {}
    for owner, group in by_owner.items():
        results.update(await _check_owner_health(db, owner, group))
    for configuration_id in await _missing_profiles(db, configurations):
        results[configuration_id].append(Finding("warning", "profile_missing", PROFILE_MISSING))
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
    schedules: dict[str, tuple[bool, str | None, bool]] = {}
    if schedule_ids := ids("schedule"):
        schedules = {
            schedule_id: (
                bool(value),
                origin,
                # One failure is retried; a schedule a person paused is only off.
                (errors or 0) >= 2
                and (bool(value) or (reason or "").startswith("auto_precheck_failures:")),
            )
            for schedule_id, value, origin, errors, reason in await db.execute(
                sa.select(
                    Schedule.schedule_id,
                    Schedule.enabled,
                    Schedule.creation_origin,
                    Schedule.consecutive_check_errors,
                    Schedule.disabled_reason,
                ).where(Schedule.schedule_id.in_(schedule_ids), Schedule.created_by == owner)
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
    servers = await _found(
        db,
        ids("mcp_server"),
        lambda found: sa.select(MCPServerRow.server_id).where(
            MCPServerRow.server_id.in_(found), MCPServerRow.owner_email == owner
        ),
    )
    accounts = await _found(
        db,
        ids("channel_account"),
        lambda found: sa.select(ChannelAccountRow.account_id).where(
            ChannelAccountRow.account_id.in_(found), ChannelAccountRow.user_email == owner
        ),
    )
    access = await _access(db, owner, ids("artifact_grant"))
    wanted = await _wanted_enabled(
        db, owner, [row.configuration_id for row, _, _ in configurations]
    )
    agents = {
        agent_id: profiles
        for agent_id, profiles in await db.execute(
            sa.select(Agent.agent_id, Agent.agent_profiles).where(
                Agent.agent_id.in_(ids("agent")),
                Agent.owner_email == owner,
                Agent.status == "active",
            )
        )
    }
    hooks = {
        f"{hook_id}@{agent_id}": enabled
        for agent_id, hook_id, enabled in await db.execute(
            sa.select(
                AgentHookAssignmentRow.agent_id,
                AgentHookAssignmentRow.hook_id,
                AgentHookAssignmentRow.enabled,
            ).where(
                AgentHookAssignmentRow.agent_id.in_(
                    {item.resource_id.rpartition("@")[2] for item in entries}
                )
            )
        )
    }
    # Hooks the person turned off or removed on purpose (``hooks.HOOK_OPT_OUTS``).
    opted_out = {
        f"{hook_id}@{agent_id}"
        for agent_id, tools in await db.execute(
            sa.select(Agent.agent_id, Agent.tools).where(
                Agent.agent_id.in_(
                    {
                        item.resource_id.rpartition("@")[2]
                        for item in entries
                        if item.kind == "hook_assignment"
                    }
                ),
                Agent.owner_email == owner,
            )
        )
        for hook_id in hook_opt_outs(tools)
    }
    routes = (
        set(
            await db.scalars(
                sa.select(InferenceRoute.name).where(
                    InferenceRoute.owner_email.in_({owner, SYSTEM_USER_EMAIL})
                )
            )
        )
        if agents
        else set()
    )
    tasks = await _latest_tasks(db, owner, list(schedules))
    pending = await pending_updates(
        db,
        owner,
        [row.configuration_id for row, _, _ in configurations if row.status == "needs_attention"],
    )
    alive = {
        "workflow": workflows,
        "schedule": set(schedules),
        "duckdb_artifact": data_files,
        "data_artifact": data_files,
        "duckdb_rows": data_files,
        "rich_document": documents,
        "package_image": data_files,
        "agent": set(agents),
        "hook_assignment": set(hooks),
        "mcp_server": servers,
        "channel_account": accounts,
    }

    results: dict[str, list[Finding]] = {}
    for row, ledger, permissions in configurations:
        found: list[Finding] = []
        if (
            row.status == "needs_attention"
            and row.configuration_id in pending
            and row.status_detail
        ):
            waiting = ledger.get(pending[row.configuration_id][0])
            found.append(
                Finding(
                    "error",
                    "apply_failed",
                    f"{row.status_detail} {RETRY_UPDATE}",
                    # A document adopted in place is named only to readers who may read
                    # it (``PackageService._as_read_by``); the finding is for everyone.
                    resource_key=(
                        waiting.resource_key
                        if waiting is not None and not in_place(waiting.detail)
                        else None
                    ),
                )
            )
        elif row.status == "needs_attention":
            found.append(Finding("error", "apply_failed", APPLY_FAILED))
        missing_files = {
            item.resource_id
            for item in ledger.values()
            if item.kind == "duckdb_artifact" and item.resource_id not in data_files
        }
        for key, item in sorted(ledger.items()):
            if item.kind not in LEDGER_KINDS:
                continue
            if item.kind == "hook_assignment" and item.resource_id in opted_out:
                continue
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
            if item.kind == "hook_assignment" and not hooks[item.resource_id]:
                found.append(Finding("warning", "hook_off", HOOK_OFF, key))
            if item.kind == "agent" and _missing_grade(item, agents[item.resource_id], routes):
                found.append(Finding("warning", "grade_unavailable", GRADE_UNAVAILABLE, key))
            if schedule_id is None:
                continue
            enabled, origin, failing = schedules[schedule_id]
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
            if failing:
                found.append(Finding("error", "task_failed", CHECK_FAILED, key, schedule_id))
            elif status == "failed":
                found.append(
                    Finding("error", "task_failed", TASK_FAILED, key, schedule_id, task_id)
                )
            elif status == "paused":
                found.append(
                    Finding("warning", "task_waiting", TASK_WAITING, key, schedule_id, task_id)
                )
        results[row.configuration_id] = sorted(found, key=lambda item: item.severity != "error")
    return results


def _missing_grade(item: PackageLedgerRow, profiles: Any, routes: set[str]) -> bool:
    """Whether a profile the app set runs on a ``cognis/<grade>`` route nobody defined."""
    for group in (item.detail or {}).get("groups") or {}:
        if not group.startswith("profile:"):
            continue
        profile = (profiles or {}).get(group.removeprefix("profile:")) or {}
        model = profile.get("model") or ""
        if model.startswith("cognis/") and model.removeprefix("cognis/") not in routes:
            return True
    return False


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
    # A plan that failed after that one still applied its done operations (an update
    # of a document can fail while the rest applies, ``Applier.run``): they count too,
    # in the order they applied.
    plans = await db.execute(
        sa.select(
            PackagePlanRow.configuration_id,
            PackagePlanRow.status,
            PackagePlanRow.operations,
            PackagePlanRow.operation_results,
        )
        .join(
            latest,
            sa.and_(
                PackagePlanRow.configuration_id == latest.c.configuration_id,
                PackagePlanRow.claimed_at >= latest.c.at,
                PackagePlanRow.status.in_(("applied", "failed")),
            ),
        )
        .order_by(PackagePlanRow.claimed_at)
    )
    wanted: dict[tuple[str, str], bool] = {}
    for configuration_id, status, operations, results in plans:
        done = {
            item.get("index") for item in results or [] if item and item.get("status") == "done"
        }
        for op in operations:
            # The schedules the plan wanted to exist, with their desired state. One
            # adopted in place is as its owner keeps it: the app wants no state of it.
            if (
                op["kind"] == "schedule"
                and op["action"] in {"create", "update", "adopt", "noop"}
                and op.get("detail") != IN_PLACE
                and (status == "applied" or op["index"] in done)
            ):
                wanted[(configuration_id, op["resource_key"])] = bool(op["payload"]["enabled"])
    return wanted


async def pending_updates(
    db: Any, owner: str, configuration_ids: list[str]
) -> dict[str, list[str]]:
    """The operations of each setup that an incomplete apply left waiting for a retry
    (``Applier.run``), by resource key.

    They wait from the latest plan that left any until a plan applies completely, or
    until a later plan did them; a plan that failed or was stopped for another reason
    in between does not end the wait.
    """
    if not configuration_ids:
        return {}
    plans = await db.execute(
        sa.select(
            PackagePlanRow.configuration_id,
            PackagePlanRow.status,
            PackagePlanRow.operations,
            PackagePlanRow.operation_results,
        )
        .where(
            PackagePlanRow.owner_email == owner,
            PackagePlanRow.configuration_id.in_(configuration_ids),
            PackagePlanRow.claimed_at.is_not(None),
        )
        .order_by(PackagePlanRow.claimed_at.desc())
    )
    pending: dict[str, list[str]] = {}
    settled: set[str] = set()
    done_later: dict[str, set[str]] = {}
    for configuration_id, status, operations, results in plans:
        if configuration_id in settled:
            continue
        if status == "applied":
            settled.add(configuration_id)
            continue
        items = [item for item in results or [] if item]
        waiting = [str(item["resource_key"]) for item in items if item.get("pending")]
        later = done_later.setdefault(configuration_id, set())
        if waiting:
            settled.add(configuration_id)
            keys = [key for key in waiting if key not in later]
            if keys:
                pending[configuration_id] = keys
            continue
        keys_by_index = {op["index"]: op["resource_key"] for op in operations or []}
        later.update(
            keys_by_index[item["index"]]
            for item in items
            if item.get("status") == "done" and item.get("index") in keys_by_index
        )
    return pending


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
    newest = {str(ref): (task_id, status) for ref, task_id, status in rows}
    superseded = await superseded_failures(
        db, owner, [task_id for task_id, status in newest.values() if status == "failed"]
    )
    return {ref: item for ref, item in newest.items() if item[0] not in superseded}


async def superseded_failures(db: Any, owner: str, failed_ids: list[str]) -> set[str]:
    """The failed tasks that a newer run of the same work has since completed.

    The same work is the same workflow with the same ``vars`` (a sweep's mode), whatever
    started the run: its schedule, an action or a person. A var that the run's pinned
    workflow definition maps in ``work`` to a step output is the value that step
    reported: a quick sweep that took a person's request for a full one reports mode
    ``full`` from its plan step. A failed run that stopped before that step keeps its
    var; a completed run that never reported it did unknown work and repairs nothing.
    A run of another workflow or with other ``vars`` does not repair the failure. A
    task without a workflow has no identity to compare, so nothing supersedes it.
    """
    if not failed_ids:
        return set()
    columns = (
        Task.task_id,
        Task.workflow_id,
        Task.created_at,
        Task.result_data,
        Task.workflow_state,
    )
    failed = {
        task_id: (workflow_id, created_at, _vars_of(result_data), _work_of(state))
        for task_id, workflow_id, created_at, result_data, state in await db.execute(
            sa.select(*columns).where(
                Task.created_by == owner,
                Task.task_id.in_(failed_ids),
                Task.workflow_id.is_not(None),
            )
        )
    }
    if not failed:
        return set()
    wanted = {
        task_id: {name: found.get(name, value) for name, value in task_vars.items()}
        for task_id, (_, _, task_vars, (_, found)) in failed.items()
    }

    def did(run_vars: dict[str, Any], work: tuple[dict[str, str], dict[str, Any]]) -> Any:
        mapping, found = work
        if any(name in run_vars and name not in found for name in mapping):
            return None
        return {name: found.get(name, value) for name, value in run_vars.items()}

    superseded: set[str] = set()
    workflows = {row[0] for row in failed.values()}
    earliest = min(row[1] for row in failed.values())
    # Newest runs first, a page at a time: the newest same work usually comes early.
    page = 0
    while True:
        batch = [
            (task_id, workflow_id, created_at, _vars_of(result_data), _work_of(state))
            for task_id, workflow_id, created_at, result_data, state in await db.execute(
                sa.select(*columns)
                .where(
                    Task.created_by == owner,
                    Task.status == "completed",
                    Task.workflow_id.in_(workflows),
                    Task.created_at > earliest,
                )
                .order_by(Task.created_at.desc(), Task.task_id)
                .offset(page)
                .limit(200)
            )
        ]
        if not batch:
            break
        page += len(batch)
        superseded |= {
            task_id
            for task_id, (workflow_id, created_at, _, _) in failed.items()
            if task_id not in superseded
            and any(
                run_workflow == workflow_id
                and run_at > created_at
                and did(run_vars, work) == wanted[task_id]
                for _, run_workflow, run_at, run_vars, work in batch
            )
        }
        if superseded == set(failed):
            break
    return superseded


def _work_of(workflow_state: Any) -> tuple[dict[str, str], dict[str, Any]]:
    """The vars a task's steps reported, as the ``work`` mapping of the definition it
    pinned names them, and that mapping. Step outputs live in the task's workflow
    state, also for steps a schedule precheck ran; a step that failed or was skipped
    reported nothing."""
    state = workflow_state if isinstance(workflow_state, dict) else {}
    definition = state.get("effective_workflow_definition")
    work = definition.get("work") if isinstance(definition, dict) else None
    if not isinstance(work, dict):
        return {}, {}
    outputs: dict[str, Any] = (
        state["step_outputs"] if isinstance(state.get("step_outputs"), dict) else {}
    )
    skipped = set(state.get("skipped_steps") or [])
    found: dict[str, Any] = {}
    for var, ref in work.items():
        step, _, name = str(ref).partition(".")
        output = outputs.get(step) if step not in skipped else None
        if not isinstance(output, dict) or output.get("error"):
            continue
        metadata = output.get("metadata")
        # A step skipped by its `when` can still publish `on_skip` fallback outputs.
        if isinstance(metadata, dict) and metadata.get("skipped"):
            continue
        reported = output.get("outputs")
        value = reported.get(name) if isinstance(reported, dict) else None
        if isinstance(value, str | int | float | bool):
            found[var] = value
    return dict(work), found


def _vars_of(result_data: Any) -> dict[str, Any]:
    return task_input_result_data(result_data).get("vars") or {}
