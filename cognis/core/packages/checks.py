"""System checks of integration setups: does the connection work now?

A check is a system check of the owner's own connection, not an agent action, so it
needs no Intaris evaluation and has no side effects. For a server on an executor it
reads what the runtime already knows (the executor reports its MCP servers, their
sign-in state and their tools); for a controller-hosted server it renews the OAuth
token at the issuer and lists the tools with it (core/controller_mcp.py ``probe``). A
check never calls a service tool.
The channel manager knows whether an account is connected.

The latest result of each check is stored in ``package_checks`` (content-free: a
status, an error code, when and how long). Health reads it; a changed result publishes
``PACKAGE_CHECK_CHANGED``. In the same transaction a failed check, or one that needs a
sign-in, opens an ``app.needs_attention`` system notice for the owner (one per setup and
check, with Fix it to the main assistant); a passing check, and removing the setup,
resolve it.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Literal

import sqlalchemy as sa

from cognis.core import controller_mcp
from cognis.core.events import Event, EventType
from cognis.core.inbox import (
    NoticeSubject,
    SystemNotice,
    resolve_system_notice,
    stage_system_notice,
)
from cognis.core.packages.health import check_issue
from cognis.core.packages.manifest import IntegrationCheckSpec, LoadedPackage
from cognis.models.channel import ChannelStatus
from cognis.models.tool import MCP_SERVER_IDS_KEY
from cognis.store.models import (
    ChannelAccountRow,
    ExecutorRow,
    InboxNotificationRow,
    MCPServerRow,
    PackageCheckRow,
    PackageConfigurationRow,
    PackageLedgerRow,
)

logger = logging.getLogger(__name__)

CheckStatus = Literal["ok", "failed", "needs_authorization"]
# The executor runtime states in which it reports its servers.
_RUNNING = {"active", "degraded"}
_NOTICE_PREFIX = "package-check:"


def notice_key(configuration_id: str, check_key: str) -> str:
    """The dedupe key of a setup's check notice."""
    return f"{_NOTICE_PREFIX}{configuration_id}:{check_key}"


def _notice(row: PackageConfigurationRow, result: CheckResult) -> SystemNotice:
    assert result.status is not None
    code, title, message = check_issue(result.status, result.error_code)
    return SystemNotice(
        user_email=row.owner_email,
        kind="app.needs_attention",
        severity="warning",
        dedupe_key=notice_key(row.configuration_id, result.key),
        title=title,
        # The package ID, never the manifest's free-text name: a notice body is Cognis's
        # own words, and Fix it hands it to the person's assistant.
        body=f"{row.package_id}: {message}",
        href=f"/apps/{row.configuration_id}",
        subject=NoticeSubject(
            package_id=row.package_id,
            configuration_id=row.configuration_id,
            check_id=result.key,
            code=result.error_code or code,
        ),
    )


async def resolve_check_notices(db: Any, owner: str, configuration_id: str) -> bool:
    """Resolve every open check notice of a setup (it is removed); in ``db``'s transaction."""
    keys = await db.scalars(
        sa.select(InboxNotificationRow.dedupe_key).where(
            InboxNotificationRow.user_email == owner,
            InboxNotificationRow.dedupe_key.startswith(f"{_NOTICE_PREFIX}{configuration_id}:"),
            InboxNotificationRow.resolved_at.is_(None),
        )
    )
    resolved = False
    for key in list(keys):
        resolved |= await resolve_system_notice(db, user_email=owner, dedupe_key=key)
    return resolved


@dataclass(frozen=True)
class CheckResult:
    """One check's outcome. ``status`` None: it could not be judged here (not stored)."""

    key: str
    status: CheckStatus | None
    error_code: str | None = None
    duration_ms: int = 0


async def run_checks(
    runtime: Any,
    row: PackageConfigurationRow,
    package: LoadedPackage,
    ledger: dict[str, PackageLedgerRow],
) -> list[CheckResult]:
    """Run every check the setup's integration declares and store what changed."""
    integration = package.manifest.integration
    if integration is None:
        return []
    results = []
    for check in integration.checks:
        started = time.monotonic()
        status, code = await _run(runtime, row.owner_email, package, ledger, check)
        results.append(
            CheckResult(check.key, status, code, int((time.monotonic() - started) * 1000))
        )
    await _store(runtime, row, package, results)
    return results


async def _run(
    runtime: Any,
    owner: str,
    package: LoadedPackage,
    ledger: dict[str, PackageLedgerRow],
    check: IntegrationCheckSpec,
) -> tuple[CheckStatus | None, str | None]:
    entry = ledger.get(check.resource)
    if check.kind == "tools_present":
        if entry is None or entry.kind != "mcp_server":
            return "failed", "server_missing"
        return await _tools_present(runtime, owner, package, check, entry.resource_id)
    if entry is None or entry.kind != "channel_account":
        return "failed", "channel_missing"
    return await _channel_status(runtime, owner, entry.resource_id)


def _wanted_tools(package: LoadedPackage, resource: str) -> set[str]:
    integration = package.manifest.integration
    assert integration is not None
    return {
        tool
        for provided in integration.provides.values()
        if provided.resource == resource
        for tool in provided.operations.values()
    }


async def _controller_tools_present(
    runtime: Any, server: MCPServerRow, wanted: set[str]
) -> tuple[CheckStatus | None, str | None]:
    found = await controller_mcp.probe(runtime.session_factory, runtime.mcp_oauth_service, server)
    if found.needs_authorization:
        return "needs_authorization", "authorization_required"
    if found.error_code is not None:
        return "failed", found.error_code
    listed = {str(item.get("name")) for item in found.tools}
    return ("ok", None) if wanted <= listed else ("failed", "tools_missing")


async def _tools_present(
    runtime: Any,
    owner: str,
    package: LoadedPackage,
    check: IntegrationCheckSpec,
    server_id: str,
) -> tuple[CheckStatus | None, str | None]:
    async with runtime.session_factory() as db:
        server = await db.get(MCPServerRow, server_id)
        if server is None or server.owner_email != owner:
            return "failed", "server_missing"
    if controller_mcp.is_controller_hosted(server):
        return await _controller_tools_present(
            runtime, server, _wanted_tools(package, check.resource)
        )
    async with runtime.session_factory() as db:
        executors = [
            executor
            for executor in await db.scalars(
                sa.select(ExecutorRow).where(
                    ExecutorRow.owner_email == owner, ExecutorRow.executor_type == "websocket"
                )
            )
            if server_id in ((executor.config or {}).get(MCP_SERVER_IDS_KEY) or [])
        ]
    if not executors:
        return "failed", "server_unassigned"
    wanted = _wanted_tools(package, check.resource)
    outcome: tuple[CheckStatus | None, str | None] = ("failed", "executor_offline")
    for executor in executors:
        if str(executor.runtime_state or "offline") not in _RUNNING:
            continue
        metadata = executor.runtime_metadata if isinstance(executor.runtime_metadata, dict) else {}
        reported = next(
            (
                item
                for item in metadata.get("mcp_servers", [])
                if isinstance(item, dict) and item.get("server_id") == server_id
            ),
            None,
        )
        if reported is None:
            outcome = ("failed", "server_not_loaded")
            continue
        if reported.get("authorization_required") is True:
            return "needs_authorization", "authorization_required"
        if reported.get("status") != "ready":
            outcome = ("failed", "server_unavailable")
            continue
        listed = {
            str(source.get("raw_tool_name"))
            for item in executor.observed_tools or []
            if isinstance(item, dict)
            and isinstance(source := item.get("source"), dict)
            and (source.get("server_id") == server_id or source.get("server_name") == server.name)
        }
        if wanted <= listed:
            return "ok", None
        outcome = ("failed", "tools_missing")
    return outcome


async def _channel_status(
    runtime: Any, owner: str, account_id: str
) -> tuple[CheckStatus | None, str | None]:
    async with runtime.session_factory() as db:
        account = await db.get(ChannelAccountRow, account_id)
    if account is None or account.user_email != owner:
        return "failed", "channel_missing"
    if not account.enabled:
        return "failed", "channel_disabled"
    manager = runtime.channel_manager() if runtime.channel_manager is not None else None
    status = await manager.get_account_status(account_id) if manager is not None else None
    if status is None:
        # The account runs on another controller; that one judges it.
        return None, None
    if status.status == ChannelStatus.CONNECTED:
        return "ok", None
    return "failed", "channel_not_connected"


async def _store(
    runtime: Any, row: PackageConfigurationRow, package: LoadedPackage, results: list[CheckResult]
) -> None:
    now = datetime.now(UTC)
    changed: list[tuple[CheckResult, str | None]] = []
    opened: list[InboxNotificationRow] = []
    resolved = False
    async with runtime.session_factory() as db:
        for result in results:
            if result.status is None:
                continue
            stored = await db.get(
                PackageCheckRow, (row.configuration_id, result.key), with_for_update=True
            )
            before = stored.status if stored is not None else None
            if stored is None:
                db.add(
                    PackageCheckRow(
                        configuration_id=row.configuration_id,
                        check_key=result.key,
                        status=result.status,
                        error_code=result.error_code,
                        ran_at=now,
                        duration_ms=result.duration_ms,
                    )
                )
            else:
                stored.status = result.status
                stored.error_code = result.error_code
                stored.ran_at = now
                stored.duration_ms = result.duration_ms
            if before != result.status:
                changed.append((result, before))
            if result.status == "ok":
                resolved |= await resolve_system_notice(
                    db,
                    user_email=row.owner_email,
                    dedupe_key=notice_key(row.configuration_id, result.key),
                )
            elif (notice := await stage_system_notice(db, _notice(row, result))) is not None:
                opened.append(notice)
        await db.commit()
    if runtime.inbox is not None:
        for notice in opened:
            await runtime.inbox.publish(notice)
        if resolved:
            await runtime.inbox.notify_changed(row.owner_email)
    if runtime.event_bus is None:
        return
    for result, before in changed:
        await runtime.event_bus.publish(
            Event(
                type=EventType.PACKAGE_CHECK_CHANGED,
                data={
                    "owner_email": row.owner_email,
                    "configuration_id": row.configuration_id,
                    "check_key": result.key,
                    "status": result.status,
                    "previous_status": before,
                    "error_code": result.error_code,
                },
            )
        )


async def stored_results(db: Any, configuration_ids: list[str]) -> dict[str, list[PackageCheckRow]]:
    """The stored results of these configurations, by configuration ID."""
    found: dict[str, list[PackageCheckRow]] = {key: [] for key in configuration_ids}
    if configuration_ids:
        for item in await db.scalars(
            sa.select(PackageCheckRow)
            .where(PackageCheckRow.configuration_id.in_(configuration_ids))
            .order_by(PackageCheckRow.check_key)
        ):
            found[item.configuration_id].append(item)
    return found
