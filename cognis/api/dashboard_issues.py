"""Bounded user-scoped projection of actionable dashboard issues."""

from __future__ import annotations

import asyncio
import hashlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, get_args
from urllib.parse import quote

import sqlalchemy as sa
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cognis.api.models import (
    DashboardIssue,
    DashboardIssueKind,
    DashboardIssueResource,
    DashboardIssuesResponse,
    DashboardIssuesSummary,
    DismissedNotice,
)
from cognis.core.doctor import waiting_for_first_connection
from cognis.core.failure_fixes import failure_fix_target
from cognis.core.mcp_values import runtime_value_issues
from cognis.core.packages.health import (
    configuration_health,
    incident_token,
    package_health,
    superseded_failures,
)
from cognis.core.packages.manifest import bundled_packages
from cognis.core.provider_monitor import REAUTHORIZATION_REQUIRED_ERROR, project_monitor
from cognis.models.tool import effective_mcp_auth_config
from cognis.models.workflow import CompletionModeFamily
from cognis.ownership import SYSTEM_USER_EMAIL
from cognis.store.models import (
    ExecutorRow,
    LLMProvider,
    MCPOAuthTokenRow,
    MCPServerRow,
    NotificationRow,
    PackageConfigurationRow,
    PackageLedgerRow,
    ProviderMonitorSnapshot,
    Schedule,
    Task,
)
from cognis.store.queries import mcp_oauth_resource_key

ISSUE_LIMIT = 50
CANDIDATE_LIMIT = 500
TOOL_OBSERVATION_STALE_AFTER = timedelta(minutes=10)
EXECUTOR_OFFLINE_GRACE = timedelta(seconds=30)
_SEVERITY_ORDER = {"critical": 0, "warning": 1, "info": 2}
_UNHEALTHY_RUNTIME_STATES = {"offline", "stale", "blocked", "error", "unavailable"}
# Kinds this module produces; the page adds its own (provider health, first-run setup).
_SERVER_KINDS = frozenset(get_args(DashboardIssueKind))


@dataclass(frozen=True)
class ExecutorIssueSnapshot:
    """Detached issue inputs; tool inventories are never hydrated."""

    executor_id: str
    name: str
    status: str
    executor_type: str
    runtime_state: str | None
    last_observed_at: datetime | None
    desired_config_version: int | None
    applied_config_version: int | None
    runtime_metadata: Any
    has_observed_tools: bool
    owner_email: str | None


def schedule_incident_token(
    schedule_id: str,
    task_id: str | None,
    last_fired_at: datetime | None,
) -> str:
    durable_run = (
        f"task:{task_id}"
        if task_id
        else f"fire:{_as_utc(last_fired_at).isoformat() if last_fired_at else 'unknown'}"
    )
    correlation = f"{schedule_id}\0{durable_run}"
    return hashlib.sha256(correlation.encode()).hexdigest()


async def _app_issues(
    session: AsyncSession, user_email: str, candidate_limit: int | None
) -> tuple[list[DashboardIssue], bool]:
    """One issue per owned, unhealthy, not dismissed app; True when candidates were cut off."""
    rows = list(
        await session.scalars(
            select(PackageConfigurationRow)
            .where(
                PackageConfigurationRow.owner_email == user_email,
                PackageConfigurationRow.status != "removed",
            )
            .order_by(PackageConfigurationRow.configuration_id)
            .limit(candidate_limit)
        )
    )
    if not rows:
        return [], False
    packages = await asyncio.to_thread(bundled_packages)
    findings = await configuration_health(
        session, [(row, packages.get(row.package_id)) for row in rows]
    )
    issues = []
    for row in rows:
        found = findings[row.configuration_id]
        if not found or row.dismissed_health_token == incident_token(found):
            continue
        health = package_health(found)
        approval = next((i for i in health.issues if i.code == "needs_owner_approval"), None)
        url = f"/apps/{quote(row.configuration_id, safe='')}"
        more = len(health.issues) - 1
        issues.append(
            _issue(
                kind="app_unhealthy",
                severity="critical" if health.status == "error" else "warning",
                resource=DashboardIssueResource(
                    type="app", id=row.configuration_id, label=row.title
                ),
                title=row.title,
                detail=approval.title
                if approval
                else health.issues[0].title + (f" and {more} more" if more else ""),
                observed_at=_optional_utc(row.updated_at),
                action_url=f"{url}?approve=1" if approval else url,
                action_label="Approve" if approval else "View",
                dismiss_token=incident_token(found),
            )
        )
    return issues, candidate_limit is not None and len(rows) == candidate_limit


async def _repaired_app_schedules(
    session: AsyncSession, user_email: str, rows: Sequence[Any]
) -> set[str]:
    # Each row unpacks as (Schedule, Task | None).
    """Schedules of installed apps whose last failed run a newer run of the same work repaired.

    An app's health decides this (``superseded_failures``); the schedule's own
    ``last_run_status`` only follows its own runs, so it stays failed until the next fire.
    """
    failed = {
        schedule.schedule_id: task.task_id
        for schedule, task in rows
        if task is not None and task.status == "failed"
    }
    if not failed:
        return set()
    in_apps = set(
        await session.scalars(
            select(PackageLedgerRow.resource_id)
            .join(
                PackageConfigurationRow,
                PackageConfigurationRow.configuration_id == PackageLedgerRow.configuration_id,
            )
            .where(
                PackageLedgerRow.kind == "schedule",
                PackageLedgerRow.resource_id.in_(failed),
                PackageConfigurationRow.owner_email == user_email,
                PackageConfigurationRow.status != "removed",
            )
        )
    )
    superseded = await superseded_failures(
        session, user_email, [failed[schedule_id] for schedule_id in in_apps]
    )
    return {schedule_id for schedule_id in in_apps if failed[schedule_id] in superseded}


async def dismiss_app_issue(
    session: AsyncSession, *, user_email: str, configuration_id: str, incident: str
) -> Literal["dismissed", "not_found", "stale"]:
    """Hide the app's current issue set when ``incident`` still names it (compare and set)."""
    row = await session.scalar(
        select(PackageConfigurationRow)
        .where(PackageConfigurationRow.configuration_id == configuration_id)
        .with_for_update()
    )
    if row is None or row.owner_email != user_email or row.status == "removed":
        return "not_found"
    packages = await asyncio.to_thread(bundled_packages)
    found = (await configuration_health(session, [(row, packages.get(row.package_id))]))[
        configuration_id
    ]
    if not found or incident != incident_token(found):
        return "stale"
    row.dismissed_health_token = incident
    await session.commit()
    return "dismissed"


_KEY_SUBJECT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@-]{0,159}$")


def notice_key(issue: DashboardIssue) -> str:
    """The key under which the person's dismissal of ``issue`` is stored.

    An issue that carries an incident token (a schedule's failed run, an app's fault) is a new
    notice with every incident, so the token is part of the key. An id the key cannot hold (a
    provider id with odd characters) is replaced by a digest of it.
    """
    subject = (
        issue.id
        if _KEY_SUBJECT.fullmatch(issue.id)
        else "h" + hashlib.sha256(issue.id.encode()).hexdigest()[:32]
    )
    if issue.dismiss_token:
        subject = f"{subject}:{issue.dismiss_token[:16]}"
    return f"{issue.kind}:{subject}"


def notice_dismissed(issue: DashboardIssue, entry: DismissedNotice | None, now: datetime) -> bool:
    """Whether ``entry`` still hides ``issue``: not snoozed past its time and not worse than dismissed."""
    if entry is None or (entry.until is not None and _as_utc(entry.until) <= now):
        return False
    return _SEVERITY_ORDER[issue.severity] >= _SEVERITY_ORDER[entry.level]


def stale_notice_keys(
    dismissed: Mapping[str, DismissedNotice], current_keys: set[str], now: datetime
) -> list[str]:
    """Dismissals that no longer mean anything: a snooze that ran out, or a notice that went away.

    A notice that is gone ended its incident, so it must show again if it comes back. Only keys of
    kinds this module produces are judged against ``current_keys``; the page keeps the others.
    """
    return [
        key
        for key, entry in dismissed.items()
        if (entry.until is not None and _as_utc(entry.until) <= now)
        or (key.partition(":")[0] in _SERVER_KINDS and key not in current_keys)
    ]


async def collect_dashboard_issues(
    session: AsyncSession,
    *,
    user_email: str,
    now: datetime | None = None,
    candidate_limit: int | None = CANDIDATE_LIMIT,
    issue_limit: int | None = ISSUE_LIMIT,
    dismissed: Mapping[str, DismissedNotice] | None = None,
    stale_keys: list[str] | None = None,
) -> DashboardIssuesResponse:
    """The person's current issues, without the notices in ``dismissed`` that still hide them.

    ``stale_keys`` receives the dismissals that can be forgotten (see ``stale_notice_keys``);
    it stays empty unless the read was complete.
    """
    dismissed = dismissed or {}
    generated_at = _as_utc(now or datetime.now(UTC))
    # PostgreSQL JSON is stored as text: casting serializes the entire catalog.
    # Inspect its type instead; empty arrays still represent an observation.
    observed_tools_present = (
        sa.func.coalesce(sa.func.json_typeof(ExecutorRow.observed_tools) != "null", False)
        if session.get_bind().dialect.name == "postgresql"
        # SQLite already stores JSON as text; compare its stored null sentinel
        # directly rather than parsing multi-megabyte arrays just for presence.
        else sa.and_(
            ExecutorRow.observed_tools.is_not(None),
            ExecutorRow.observed_tools != sa.literal("null", type_=sa.String),
        )
    )
    executor_rows = list(
        (
            await session.execute(
                select(
                    ExecutorRow.executor_id,
                    ExecutorRow.name,
                    ExecutorRow.status,
                    ExecutorRow.executor_type,
                    ExecutorRow.runtime_state,
                    ExecutorRow.last_observed_at,
                    ExecutorRow.desired_config_version,
                    ExecutorRow.applied_config_version,
                    ExecutorRow.runtime_metadata,
                    observed_tools_present.label("has_observed_tools"),
                    ExecutorRow.owner_email,
                )
                .where(
                    sa.or_(
                        ExecutorRow.owner_email == user_email,
                        ExecutorRow.owner_email == SYSTEM_USER_EMAIL,
                        ExecutorRow.owner_email.is_(None),
                    )
                )
                .order_by(ExecutorRow.executor_id)
                .limit(candidate_limit)
            )
        ).all()
    )
    server_rows = list(
        (
            await session.scalars(
                select(MCPServerRow)
                .where(
                    sa.or_(
                        MCPServerRow.owner_email == user_email,
                        MCPServerRow.owner_email == SYSTEM_USER_EMAIL,
                    )
                )
                .order_by(MCPServerRow.server_id)
                .limit(candidate_limit)
            )
        ).all()
    )
    server_by_id = {row.server_id: row for row in server_rows}
    oauth_rows = list(
        (
            await session.scalars(
                select(MCPOAuthTokenRow)
                .join(MCPServerRow, MCPServerRow.server_id == MCPOAuthTokenRow.mcp_server_id)
                .where(
                    MCPOAuthTokenRow.user_email == user_email,
                    sa.or_(
                        MCPServerRow.owner_email == user_email,
                        MCPServerRow.owner_email == SYSTEM_USER_EMAIL,
                    ),
                )
                .order_by(MCPOAuthTokenRow.token_id)
                .limit(candidate_limit)
            )
        ).all()
    )
    # A schedule is folded into its app's issue only while that issue is shown.
    app_issues, apps_truncated = await _app_issues(session, user_email, candidate_limit)
    covered_apps = [issue.resource.id for issue in app_issues]
    app_schedules = select(PackageLedgerRow.resource_id).where(
        PackageLedgerRow.kind == "schedule",
        PackageLedgerRow.configuration_id.in_(covered_apps),
    )
    schedule_rows = list(
        (
            await session.execute(
                select(Schedule, Task)
                .outerjoin(
                    Task,
                    sa.and_(
                        Task.task_id == Schedule.last_terminal_task_id,
                        Task.created_by == user_email,
                    ),
                )
                .outerjoin(
                    NotificationRow,
                    NotificationRow.notification_id
                    == sa.literal("notif_schedule_") + Schedule.schedule_id,
                )
                .where(
                    Schedule.created_by == user_email,
                    Schedule.schedule_id.not_in(app_schedules),
                    sa.or_(
                        NotificationRow.notification_id.is_(None),
                        NotificationRow.status == "pending",
                    ),
                    sa.or_(
                        sa.and_(
                            Schedule.last_run_status == "failed",
                            Schedule.enabled.is_(True),
                            # Otherwise the schedule's agent handles its failures;
                            # the person hears only when it switches itself off.
                            Schedule.completion_mode_family == CompletionModeFamily.DIRECT.value,
                        ),
                        Schedule.disabled_reason.like("auto_consecutive_failures:%"),
                    ),
                )
                .order_by(Schedule.updated_at.desc(), Schedule.schedule_id)
                .limit(candidate_limit)
            )
        ).all()
    )

    issues: list[DashboardIssue] = []
    for row in executor_rows:
        snapshot = ExecutorIssueSnapshot(*row)
        # The same classification as Doctor: waiting is not a problem to act on.
        if waiting_for_first_connection(snapshot, user_email):
            continue
        issues.extend(_executor_issues(snapshot, server_by_id=server_by_id, now=generated_at))
    oauth_by_server: dict[str, list[MCPOAuthTokenRow]] = {}
    for oauth_row in oauth_rows:
        oauth_by_server.setdefault(oauth_row.mcp_server_id, []).append(oauth_row)
    for server_id, rows in oauth_by_server.items():
        server = server_by_id.get(server_id)
        if server is not None:
            issue = _oauth_issue(rows, server)
            if issue is not None:
                issues.append(issue)
    repaired = await _repaired_app_schedules(session, user_email, schedule_rows)
    for schedule, task in schedule_rows:
        if schedule.schedule_id in repaired:
            continue
        issue = _schedule_issue(schedule)
        if task is not None:
            issue.task_id = task.task_id
            issue.task_retry_available = task.status == "failed"
            target = await failure_fix_target(session, task)
            if target is not None:
                issue.agent_id = target.agent_id
                issue.agent_name = target.agent_name
                issue.agent_conversation_id = target.conversation_id
                issue.agent_fix = target.state
        issues.append(issue)

    issues.extend(app_issues)

    provider_rows = (
        await session.execute(
            select(LLMProvider, ProviderMonitorSnapshot)
            .join(ProviderMonitorSnapshot)
            .where(
                LLMProvider.status == "active",
                LLMProvider.owner_email.in_([user_email, SYSTEM_USER_EMAIL]),
            )
            .order_by(LLMProvider.provider_id)
            .limit(candidate_limit)
        )
    ).all()
    for provider, snapshot in provider_rows:
        observation = project_monitor(provider, snapshot, now=generated_at)
        action_url = f"/settings?tab=providers&provider={quote(provider.provider_id, safe='')}"
        resource = DashboardIssueResource(
            type="llm_provider", id=provider.provider_id, label=provider.display_name
        )
        if observation.error == REAUTHORIZATION_REQUIRED_ERROR:
            issues.append(
                DashboardIssue(
                    id=f"provider-monitor:{provider.provider_id}",
                    severity="critical",
                    kind="provider_auth",
                    title=f"{provider.display_name} needs reauthorization",
                    detail=observation.health_detail,
                    resource=resource,
                    observed_at=observation.checked_at,
                    action_url=action_url,
                    action_label="Reauthorize",
                )
            )
        elif observation.alert_severity:
            unhealthy = observation.health_status in {"error", "warning"} or bool(observation.error)
            issues.append(
                DashboardIssue(
                    id=f"provider-monitor:{provider.provider_id}",
                    severity=observation.alert_severity,
                    kind="provider_health" if unhealthy else "provider_quota",
                    title=f"{provider.display_name}: {'health check needs attention' if unhealthy else 'low available quota'}",
                    detail=observation.error or observation.health_detail
                    if unhealthy
                    else f"Remaining usage is at or below the configured {observation.alert_severity} threshold.",
                    resource=resource,
                    observed_at=observation.checked_at,
                    action_url=action_url,
                    action_label="Provider",
                )
            )

    issues.sort(key=_issue_sort_key)
    for issue in issues:
        issue.notice_key = notice_key(issue)
    sources_truncated = apps_truncated or any(
        len(rows) == candidate_limit
        for rows in (executor_rows, server_rows, oauth_rows, schedule_rows, provider_rows)
    )
    if stale_keys is not None and not sources_truncated:
        # Only a complete read can say which notices are gone.
        stale_keys.extend(
            stale_notice_keys(dismissed, {notice_key(issue) for issue in issues}, generated_at)
        )
    issues = [
        issue
        for issue in issues
        if not notice_dismissed(issue, dismissed.get(notice_key(issue)), generated_at)
    ]
    total = len(issues)
    selected = issues[:issue_limit]
    return DashboardIssuesResponse(
        generated_at=generated_at,
        issues=selected,
        summary=DashboardIssuesSummary(
            total=total,
            critical=sum(issue.severity == "critical" for issue in issues),
            warning=sum(issue.severity == "warning" for issue in issues),
            info=sum(issue.severity == "info" for issue in issues),
            truncated=(issue_limit is not None and total > issue_limit) or sources_truncated,
        ),
    )


def _executor_issues(
    row: ExecutorIssueSnapshot,
    *,
    server_by_id: dict[str, MCPServerRow],
    now: datetime,
) -> list[DashboardIssue]:
    if row.status != "active":
        return []
    observed_at = _optional_utc(row.last_observed_at)
    resource = DashboardIssueResource(type="executor", id=row.executor_id, label=row.name)
    action_url = "/settings?tab=executors"
    issues: list[DashboardIssue] = []
    runtime_state = str(row.runtime_state or "offline")
    offline_in_grace = (
        runtime_state == "offline"
        and observed_at is not None
        and now - observed_at < EXECUTOR_OFFLINE_GRACE
    )
    if (
        row.executor_type == "websocket"
        and runtime_state in _UNHEALTHY_RUNTIME_STATES
        and not offline_in_grace
    ):
        issues.append(
            _issue(
                kind="executor_unavailable",
                severity="critical",
                resource=resource,
                title=f"{row.name} is unavailable",
                detail=f"The executor runtime state is {runtime_state}.",
                observed_at=observed_at,
                action_url=action_url,
            )
        )
    elif row.executor_type == "websocket" and runtime_state == "degraded":
        issues.append(
            _issue(
                kind="executor_degraded",
                severity="warning",
                resource=resource,
                title=f"{row.name} is degraded",
                detail="The executor reported a degraded runtime state.",
                observed_at=observed_at,
                action_url=action_url,
            )
        )
    desired = int(row.desired_config_version or 0)
    applied = int(row.applied_config_version or 0)
    if desired != applied:
        issues.append(
            _issue(
                kind="executor_config_not_converged",
                severity="warning",
                resource=resource,
                title=f"{row.name} configuration is not applied",
                detail=f"The executor applied version {applied}, but version {desired} is required.",
                observed_at=observed_at,
                action_url=action_url,
            )
        )
    if row.executor_type == "websocket" and runtime_state in {"active", "degraded"}:
        if observed_at is None or not row.has_observed_tools:
            issues.append(
                _issue(
                    kind="tool_observation_missing",
                    severity="warning",
                    resource=resource,
                    title=f"{row.name} has no tool observation",
                    detail="The executor has not reported its available tools.",
                    observed_at=observed_at,
                    action_url=action_url,
                )
            )
        elif now - observed_at > TOOL_OBSERVATION_STALE_AFTER:
            issues.append(
                _issue(
                    kind="tool_observation_stale",
                    severity="warning",
                    resource=resource,
                    title=f"{row.name} tool observation is stale",
                    detail="The executor tool observation is older than 10 minutes.",
                    observed_at=observed_at,
                    action_url=action_url,
                )
            )
    metadata = row.runtime_metadata if isinstance(row.runtime_metadata, dict) else {}
    unavailable: set[str] = set()
    for item in metadata.get("mcp_servers", []):
        if not isinstance(item, dict) or item.get("status") in {None, "ready", "disabled"}:
            continue
        server_id = item.get("server_id")
        if not isinstance(server_id, str):
            continue
        server = server_by_id.get(server_id)
        if server is None or server.status != "active":
            continue
        unavailable.add(server_id)
        auth_fault = item.get("authorization_required") is True
        value_issues = runtime_value_issues(metadata, server_id)
        mcp_resource = DashboardIssueResource(
            type="mcp_server", id=server.server_id, label=server.name
        )
        issues.append(
            _issue(
                kind="mcp_auth_fault" if auth_fault else "mcp_runtime_fault",
                severity="critical" if auth_fault else "warning",
                resource=mcp_resource,
                title=(
                    f"{server.name} needs authorization"
                    if auth_fault
                    else f"{server.name} runtime is unavailable"
                ),
                detail=(
                    f"The MCP server failed on executor {row.name} because authorization is required."
                    if auth_fault
                    else f"It does not run on executor {row.name}. {value_issues[0]['message']}"
                    if value_issues
                    else f"The MCP server reported status {item.get('status')} on executor {row.name}."
                ),
                observed_at=observed_at,
                action_url="/settings?tab=tools",
                discriminator=row.executor_id,
            )
        )
    for server_id, server in server_by_id.items():
        # The server runs, but not with the value its configuration names now.
        if server_id in unavailable or server.status != "active":
            continue
        for value_issue in runtime_value_issues(metadata, server_id)[:1]:
            issues.append(
                _issue(
                    kind="mcp_runtime_fault",
                    severity="warning",
                    resource=DashboardIssueResource(
                        type="mcp_server", id=server.server_id, label=server.name
                    ),
                    title=f"{server.name} runs with an older stored value",
                    detail=f"On executor {row.name}: {value_issue['message']}",
                    observed_at=observed_at,
                    action_url="/settings?tab=tools",
                    discriminator=row.executor_id,
                )
            )
    return issues


def _oauth_issue(
    rows: list[MCPOAuthTokenRow],
    server: MCPServerRow,
) -> DashboardIssue | None:
    if server.status != "active":
        return None
    auth_config = effective_mcp_auth_config(server.auth_config, server.headers)
    if auth_config.type != "oauth2":
        return None
    issuer = (auth_config.issuer or auth_config.authorization_server or "").rstrip("/")
    resource_key = mcp_oauth_resource_key(auth_config.resource or server.url)
    current_rows = [
        row for row in rows if row.issuer.rstrip("/") == issuer and row.resource_key == resource_key
    ]
    if not current_rows or any(row.status == "active" for row in current_rows):
        return None
    row = max(
        current_rows,
        key=lambda item: (
            _optional_utc(item.updated_at) or datetime.min.replace(tzinfo=UTC),
            item.token_id,
        ),
    )
    return _issue(
        kind="mcp_auth_fault",
        severity="critical",
        resource=DashboardIssueResource(type="mcp_server", id=server.server_id, label=server.name),
        title=f"{server.name} needs authorization",
        detail=f"The MCP authorization state is {row.status}.",
        observed_at=_optional_utc(row.last_refresh_error_at or row.updated_at),
        action_url="/settings?tab=tools",
        discriminator="oauth",
    )


def _schedule_issue(
    row: Schedule,
) -> DashboardIssue:
    auto_disabled = not row.enabled and str(row.disabled_reason or "").startswith(
        "auto_consecutive_failures:"
    )
    return _issue(
        kind="schedule_auto_disabled" if auto_disabled else "schedule_failed",
        severity="critical" if auto_disabled else "warning",
        resource=DashboardIssueResource(type="schedule", id=row.schedule_id, label=row.name),
        title=(f"{row.name} was automatically disabled" if auto_disabled else f"{row.name} failed"),
        detail=f"{int(row.consecutive_errors or 0)} consecutive failures.",
        observed_at=_optional_utc(row.updated_at),
        action_url=f"/schedules/{quote(row.schedule_id, safe='')}",
        action_label="View schedule",
        dismiss_token=schedule_incident_token(
            row.schedule_id,
            row.last_terminal_task_id,
            row.last_fired_at,
        ),
    )


def _issue(
    *,
    kind: str,
    severity: str,
    resource: DashboardIssueResource,
    title: str,
    detail: str,
    observed_at: datetime | None,
    action_url: str,
    action_label: str = "View",
    dismiss_token: str | None = None,
    discriminator: str = "",
) -> DashboardIssue:
    stable_key = "\0".join((kind, resource.type, resource.id, discriminator))
    issue_id = f"issue_{hashlib.sha256(stable_key.encode()).hexdigest()[:20]}"
    return DashboardIssue(
        id=issue_id,
        severity=severity,
        kind=kind,
        title=title,
        detail=detail,
        resource=resource,
        observed_at=observed_at,
        action_url=action_url,
        action_label=action_label,
        dismiss_token=dismiss_token,
    )


def _issue_sort_key(issue: DashboardIssue) -> tuple[int, float, str]:
    observed = issue.observed_at.timestamp() if issue.observed_at is not None else float("-inf")
    return (_SEVERITY_ORDER[issue.severity], -observed, issue.id)


def _optional_utc(value: datetime | None) -> datetime | None:
    return _as_utc(value) if value is not None else None


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)
