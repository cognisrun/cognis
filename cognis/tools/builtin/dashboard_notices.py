"""dashboard_notices: an agent manages which dashboard notices its person dismissed or snoozed."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, cast, get_args

from sqlalchemy.ext.asyncio import AsyncSession

from cognis.api.dashboard_issues import collect_dashboard_issues, notice_dismissed
from cognis.api.models import (
    PAGE_NOTICE_KINDS,
    ROW_NOTICE_KINDS,
    DashboardIssue,
    DashboardIssueSeverity,
)
from cognis.core.user_preferences import UserPreferencesService
from cognis.models.tool import NativeToolDefinition as ToolDefinition
from cognis.models.tool import ToolCapability, ToolSource
from cognis.runtime_context import RuntimeAccessContext
from cognis.tools.registry import ToolExecutionContext

# Notices the dashboard page computes itself (not listed by the server), by their keys.
PAGE_NOTICES = [
    "provider_unavailable:provider-memory",
    "provider_unavailable:provider-guardrails",
    "provider_unavailable:provider-llm",
    "getting_started:getting-started",
]

DASHBOARD_NOTICES_TOOL = ToolDefinition(
    name="dashboard_notices",
    description=(
        "List, dismiss or restore the notices on the person's dashboard (low provider quota, provider "
        "authorization, executor and MCP health, failed schedules, app health, first-run setup). The "
        "choice is the person's own and holds on every device. A dismissed notice returns only when it "
        "gets worse (a quota alert dismissed at warning returns at critical), when it ends and comes "
        "back as a new incident, or at `until` for a snooze. list returns every current notice with its "
        "key, severity and whether it is dismissed, plus the keys of the notices only the page computes; "
        "dismiss takes a key from list (for a page notice also its severity, default critical); restore "
        "forgets the dismissal. A row (keys starting work:, attention: or notification:) is dismissed the "
        "same way and the item stays where it lives; a question or approval that waits for the person "
        "(attention:) can only be put off with `until`."
    ),
    parameters={
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["list", "dismiss", "restore"]},
            "key": {
                "type": "string",
                "description": "The notice key from list, for dismiss and restore.",
            },
            "severity": {
                "type": "string",
                "enum": ["critical", "warning", "info"],
                "description": "For a page notice: hide it up to this severity. Default critical.",
            },
            "until": {
                "type": "string",
                "description": "ISO 8601 time, within a year: dismiss as a snooze that ends then. Omit to dismiss until it gets worse.",
            },
        },
        "required": ["action"],
    },
    source=ToolSource(type="builtin"),
    category="system",
    read_only=False,
    capabilities=[ToolCapability.WRITE],
)


def dashboard_notices_tools() -> list[ToolDefinition]:
    """Return the dashboard notices tool definition."""
    return [DASHBOARD_NOTICES_TOOL]


def build_dashboard_notices_tool_handlers(
    service: UserPreferencesService,
    session_factory: Callable[[], AsyncSession],
    runtime_access: RuntimeAccessContext | None,
) -> dict[str, Any]:
    """Build the handler for the runtime's controller-verified user, never a value from the call."""

    async def handler(arguments: dict[str, Any], context: ToolExecutionContext) -> dict[str, Any]:
        del context
        user_email = runtime_access.user_email if runtime_access is not None else None
        if not user_email:
            raise ValueError("User context is unavailable")
        action = arguments.get("action")
        key = arguments.get("key")
        if action == "list":
            dismissed = await service.dismissed_notices(user_email)
            now = datetime.now(UTC)
            issues = await _current_issues(session_factory, user_email)
            return {
                "notices": [
                    {
                        "key": issue.notice_key,
                        "severity": issue.severity,
                        "title": issue.title,
                        "detail": issue.detail,
                        "dismissed": notice_dismissed(issue, dismissed.get(issue.notice_key), now),
                    }
                    for issue in issues.values()
                ],
                "page_notices": PAGE_NOTICES,
            }
        if action not in ("dismiss", "restore") or not isinstance(key, str):
            raise ValueError("dismiss and restore need key")
        if action == "restore":
            await service.restore_notices(user_email, [key])
            return {"restored": key}
        until = arguments.get("until")
        kind = key.partition(":")[0]
        level: DashboardIssueSeverity
        if kind in PAGE_NOTICE_KINDS or kind in ROW_NOTICE_KINDS:
            severity = arguments.get("severity") or "critical"
            if severity not in get_args(DashboardIssueSeverity):
                raise ValueError("severity is critical, warning or info")
            level = cast(DashboardIssueSeverity, severity)
        else:
            issue = (await _current_issues(session_factory, user_email)).get(key)
            if issue is None:
                raise ValueError(f"{key} is not a current notice; use list")
            level = issue.severity
        await service.dismiss_notice(
            user_email,
            key,
            level,
            datetime.fromisoformat(until) if isinstance(until, str) else None,
        )
        return {"dismissed": key, "severity": level}

    return {DASHBOARD_NOTICES_TOOL.name: handler}


async def _current_issues(
    session_factory: Callable[[], AsyncSession], user_email: str
) -> dict[str, DashboardIssue]:
    """Every current issue of the person, by notice key, however many there are."""
    async with session_factory() as session:
        response = await collect_dashboard_issues(session, user_email=user_email, issue_limit=None)
    return {issue.notice_key: issue for issue in response.issues}
