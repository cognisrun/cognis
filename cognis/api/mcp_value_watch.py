"""Keep running MCP servers on the current values of their credentials and secrets.

A stored value can change without anybody saving the MCP server: in a vault, or in another part
of Cognis. This watcher compares the values with what each executor runs with and replaces only
the servers whose values changed.

Every replica runs a watcher and checks only the executors connected to it.

Owned state: in-memory backoff per server; the applied revisions, value warnings and unsettled
servers in the executor's ``runtime_metadata``, written under that executor's reconcile lock by
the replica that owns its connection. Locks: a check lock per executor, then the reconcile lock
around one change; no database session is open while a vault or an executor is awaited. Side
effects: one executor RPC per changed server; reading a value is never reported to its vault,
handing it over is. Cancellation: ``stop`` cancels the loop and every running check; a
replacement that already reached the executor finishes there. A server is stored as unsettled
before its executor is asked, so the replica the executor reconnects to asks again instead of
guessing. Retry: every change is idempotent by revision; failures back off, a user's change
starts over.
"""

from __future__ import annotations

import asyncio
import random
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from enum import StrEnum
from time import monotonic
from typing import Any

from cognis.api.executor_runtime import (
    _get_executor_lock,
    _persist_runtime_state,
    _reported_mcp_revisions,
    _sanitize_configure_result_runtime_metadata,
    executor_replaces_mcp_servers,
    may_have_been_delivered,
    publish_mcp_runtime_change,
    ready_negotiated_capabilities,
    reload_mcp_server_credentials_locked,
    schedule_executor_reconfigure,
)
from cognis.api.executor_ws import (
    ServerValueState,
    _resolve_executor_mcp_payload,
    resolve_server_value_state,
)
from cognis.core.mcp_values import (
    MCP_REVISIONS_KEY,
    MCP_VALUE_WARNINGS_KEY,
    VALUE_RESOLUTION_PHASE,
    MCPValueIssue,
    applied_revision,
    revision_fingerprint,
    server_revision,
    server_uses_references,
    unsettled_servers,
    value_failure_status,
    value_failure_warning,
    with_unsettled,
)
from cognis.core.value_references import ValueReferenceResolver
from cognis.logging import get_logger
from cognis.models.tool import MCP_SERVER_IDS_KEY, effective_mcp_auth_config
from cognis.store.queries import (
    bump_executor_reconfigure_generation,
    get_executor_row,
    get_mcp_server,
    list_executors,
)

_logger = get_logger(__name__)

CHECK_INTERVAL_SECONDS = 60.0
REPLACE_TIMEOUT_SECONDS = 120.0
_FIRST_RETRY_SECONDS = 60.0
_MAX_RETRY_SECONDS = 1800.0
# Handled by the replica that owns the executor's connection, never by an executor.
CHECK_VALUES_METHOD = "executor.mcp.check_values"

NEEDS_EXECUTOR_UPDATE = "mcp_rotation_needs_executor_update"
ROTATION_FAILED = "mcp_rotation_failed"
_VALUES_FIELD = "values"


class _Action(StrEnum):
    NOTHING = "nothing"
    # The executor already runs with these values but never reported them: only remember them.
    ADOPT = "adopt"
    REPLACE = "replace"
    STOP = "stop"
    # Change only what is shown about the server.
    REPORT = "report"


@dataclass(frozen=True)
class _Decision:
    action: _Action
    warnings: tuple[MCPValueIssue, ...] = ()


@dataclass
class _Backoff:
    # What was tried. A different action or value is not held back by it.
    attempt: str
    attempts: int = 0
    not_before: float = 0.0


def _server_status(metadata: Mapping[str, Any], server_id: str) -> Mapping[str, Any] | None:
    for item in metadata.get("mcp_servers") or []:
        if isinstance(item, Mapping) and item.get("server_id") == server_id:
            return item
    return None


def _shown_warnings(metadata: Mapping[str, Any], server_id: str) -> list[dict[str, Any]]:
    warnings = metadata.get(MCP_VALUE_WARNINGS_KEY)
    shown = warnings.get(server_id) if isinstance(warnings, Mapping) else None
    return [item for item in shown if isinstance(item, dict)] if isinstance(shown, list) else []


def _runs_with_current_values(applied: Mapping[str, Any] | None, state: ServerValueState) -> bool:
    if applied is None:
        return False
    if state.token_revision is not None:
        return applied == server_revision(state.token_revision, state.fingerprint)
    return revision_fingerprint(applied) == state.fingerprint


def decide(
    metadata: Mapping[str, Any], server: Any, state: ServerValueState, *, replaces: bool
) -> _Decision:
    """What to do about one server, from what its executor runs with and its values now."""

    server_id = str(server.server_id)
    status = _server_status(metadata, server_id)
    shown = _shown_warnings(metadata, server_id)
    codes = {str(item.get("code")) for item in shown}
    running = status is None or status.get("status") == "ready"
    stopped_by_values = (
        not running and status is not None and (status.get("phase") == VALUE_RESOLUTION_PHASE)
    )
    if (
        not running
        and status is not None
        and status.get("authorization_required")
        and effective_mcp_auth_config(server.auth_config, server.headers).type == "oauth2"
    ):
        # The user has to sign in first; that flow configures the executor again.
        return _Decision(_Action.NOTHING)
    if server_id in unsettled_servers(metadata) and not state.transient:
        # Only the executor knows whether the server runs, and with which values.
        return _Decision(_Action.STOP if state.issues else _Action.REPLACE)
    if state.issues:
        issues = [issue.as_dict() for issue in state.issues]
        if running and state.transient:
            warnings = tuple(replace(issue, severity="warning") for issue in state.issues)
            unchanged = shown == [issue.as_dict() for issue in warnings]
            return _Decision(_Action.NOTHING if unchanged else _Action.REPORT, warnings)
        if running:
            return _Decision(_Action.STOP)
        if stopped_by_values and status is not None and status.get("value_issues") == issues:
            return _Decision(_Action.NOTHING)
        return _Decision(_Action.REPORT if state.transient or stopped_by_values else _Action.STOP)
    if stopped_by_values:
        return _Decision(_Action.REPLACE)
    applied = applied_revision(metadata, server_id)
    current = _runs_with_current_values(applied, state)
    if running:
        if current:
            return _Decision(_Action.REPORT if shown else _Action.NOTHING)
        if server.transport == "stdio":
            if applied is None and NEEDS_EXECUTOR_UPDATE not in codes:
                # Configured by a controller that did not track values. Restarting every such
                # server after an upgrade would interrupt work for nothing.
                return _Decision(_Action.ADOPT)
            if not replaces:
                warning = MCPValueIssue(
                    field=_VALUES_FIELD,
                    code=NEEDS_EXECUTOR_UPDATE,
                    message=(
                        "A stored value of this server changed, but its executor is too old to "
                        "restart the server safely. Update the executor to apply it."
                    ),
                    severity="warning",
                )
                unchanged = shown == [warning.as_dict()]
                return _Decision(_Action.NOTHING if unchanged else _Action.REPORT, (warning,))
        return _Decision(_Action.REPLACE)
    if applied is None and not replaces:
        # Nothing says that a value changed, and trying would restart every server of this executor.
        return _Decision(_Action.NOTHING)
    # Down for another reason. A changed value may be exactly what repairs it.
    if ROTATION_FAILED in codes or not current:
        return _Decision(_Action.REPLACE)
    return _Decision(_Action.NOTHING)


def _attempt(decision: _Decision, state: ServerValueState) -> str:
    revision = server_revision(state.token_revision, state.fingerprint) or {}
    return f"{decision.action} {revision.get('token_id')} {revision.get('token_version')}"


class MCPValueWatcher:
    """Checks the values of the MCP servers of every executor this replica is connected to."""

    def __init__(
        self,
        app: Any,
        *,
        interval_seconds: float = CHECK_INTERVAL_SECONDS,
        clock: Callable[[], float] = monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._app = app
        self._interval = interval_seconds
        self._clock = clock
        self._sleep = sleep
        self._locks: dict[str, asyncio.Lock] = {}
        self._backoff: dict[tuple[str, str], _Backoff] = {}
        self._loop_task: asyncio.Task[None] | None = None
        self._checks: set[asyncio.Task[None]] = set()

    def start(self) -> None:
        if self._loop_task is None:
            self._loop_task = asyncio.create_task(self._run(), name="mcp-value-watch")

    async def stop(self) -> None:
        tasks = [*self._checks, *([self._loop_task] if self._loop_task is not None else [])]
        self._loop_task = None
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def check_soon(self, executor_id: str) -> None:
        """Check one connected executor now, because somebody changed a value or it reconnected."""

        self._own(self._check_logged(executor_id, forget_backoff=True))

    def check_owner_soon(self, owner_email: str | None) -> None:
        """Check the executors of ``owner_email``, or everyone's, wherever they are connected."""

        self._own(self._check_owner(owner_email))

    async def check_all(self) -> None:
        connected = self._websocket().local_executor_ids()
        for executor_id in set(self._locks) - set(connected):
            if not self._locks[executor_id].locked():
                self._forget(executor_id)
        for executor_id in connected:
            await self._check_logged(executor_id)

    async def check_executor(self, executor_id: str, *, forget_backoff: bool = False) -> None:
        """Bring every server of one executor to its current values, one after the other."""

        async with self._locks.setdefault(executor_id, asyncio.Lock()):
            if forget_backoff:
                self._forget_backoff(executor_id)
            connection = self._websocket().get_local_connection(executor_id)
            if connection is None or ready_negotiated_capabilities(connection)["inference_only"]:
                # An inference-only executor runs no MCP servers and gets no values.
                return
            row = await self._settled_row(executor_id)
            if row is None:
                return
            resolver = self._resolver()
            for server in await self._watched_servers(row):
                key = (executor_id, str(server.server_id))
                state = await resolve_server_value_state(
                    row, server, self._app.state.providers, resolver
                )
                decision = decide(
                    row.runtime_metadata or {},
                    server,
                    state,
                    replaces=executor_replaces_mcp_servers(connection),
                )
                if decision.action is _Action.NOTHING:
                    self._backoff.pop(key, None)
                    continue
                waiting = self._backoff.get(key)
                if (
                    waiting is not None
                    and waiting.attempt == _attempt(decision, state)
                    and self._clock() < waiting.not_before
                ):
                    continue
                await self._change(executor_id, str(server.server_id), connection)

    # -- internals ---------------------------------------------------------------------------

    def _websocket(self) -> Any:
        return self._app.state.providers.executor.websocket

    def _resolver(self, *, confirm: bool = False) -> ValueReferenceResolver:
        providers = self._app.state.providers
        return ValueReferenceResolver(
            secrets=providers.secrets, credentials=providers.credentials, confirm=confirm
        )

    def _own(self, coro: Any) -> None:
        task = asyncio.create_task(coro, name="mcp-value-check")
        self._checks.add(task)
        task.add_done_callback(self._checks.discard)

    def _forget_backoff(self, executor_id: str) -> None:
        for key in [key for key in self._backoff if key[0] == executor_id]:
            del self._backoff[key]

    def _forget(self, executor_id: str) -> None:
        self._locks.pop(executor_id, None)
        self._forget_backoff(executor_id)

    async def _run(self) -> None:
        while True:
            # Jitter keeps replicas from asking a vault at the same moment.
            await self._sleep(self._interval * random.uniform(0.9, 1.1))
            await self.check_all()

    async def _check_logged(self, executor_id: str, *, forget_backoff: bool = False) -> None:
        try:
            await self.check_executor(executor_id, forget_backoff=forget_backoff)
        except Exception as exc:
            # One executor must not stop the others. The class only: a message can hold values.
            _logger.warning(
                "mcp values: check failed",
                extra={
                    "extra_data": {
                        "executor_id": executor_id,
                        "error_class": type(exc).__name__,
                    }
                },
            )

    async def _check_owner(self, owner_email: str | None) -> None:
        async with self._app.state.session_factory() as session:
            rows = await list_executors(session, defer_observed_tools=True)
            executor_ids = [
                str(row.executor_id)
                for row in rows
                if row.executor_type == "websocket"
                and (owner_email is None or row.owner_email == owner_email)
                and (row.config or {}).get(MCP_SERVER_IDS_KEY)
            ]
        websocket = self._websocket()
        for executor_id in executor_ids:
            if websocket.get_local_connection(executor_id) is not None:
                await self._check_logged(executor_id, forget_backoff=True)
                continue
            forwarded = websocket.get_connection(executor_id)
            if forwarded is None:
                continue
            try:
                await forwarded.rpc_call(
                    CHECK_VALUES_METHOD, {"executor_id": executor_id}, timeout=30.0
                )
            except Exception as exc:
                # The owning replica finds the change by itself within one interval.
                _logger.info(
                    "mcp values: another replica could not be asked to check now",
                    extra={
                        "extra_data": {
                            "executor_id": executor_id,
                            "error_class": type(exc).__name__,
                        }
                    },
                )

    async def _settled_row(self, executor_id: str) -> Any | None:
        """The executor's row unless a configuration is pending, which reads values itself."""

        async with self._app.state.session_factory() as session:
            row = await get_executor_row(session, executor_id, defer_observed_tools=True)
        if (
            row is None
            or row.executor_type != "websocket"
            or row.status != "active"
            or row.runtime_state not in {"active", "degraded"}
            or int(row.applied_config_version or 0) != int(row.desired_config_version or 0)
        ):
            return None
        return row

    async def _watched_servers(self, row: Any) -> list[Any]:
        server_ids = (row.config or {}).get(MCP_SERVER_IDS_KEY)
        if not isinstance(server_ids, list):
            return []
        servers = []
        async with self._app.state.session_factory() as session:
            for server_id in server_ids:
                server = await get_mcp_server(
                    session, str(server_id), owner_email=row.owner_email, include_shared=True
                )
                if server is not None and server.status == "active":
                    servers.append(server)
        return [server for server in servers if server_uses_references(server)]

    async def _change(self, executor_id: str, server_id: str, connection: Any) -> None:
        """Decide again under the executor's lock and act on it.

        A vault must confirm the values before a server is replaced or stopped: this replica's
        copy can be older than what another one already handed over.
        """

        async with _get_executor_lock(self._app, executor_id):
            if self._websocket().get_local_connection(executor_id) is not connection:
                return
            row = await self._settled_row(executor_id)
            if row is None:
                return
            server = next(
                (item for item in await self._watched_servers(row) if item.server_id == server_id),
                None,
            )
            if server is None:
                return
            replaces = executor_replaces_mcp_servers(connection)
            for confirm in (False, True):
                resolver = self._resolver(confirm=confirm)
                state = await resolve_server_value_state(
                    row, server, self._app.state.providers, resolver
                )
                decision = decide(row.runtime_metadata or {}, server, state, replaces=replaces)
                if decision.action not in {_Action.REPLACE, _Action.STOP}:
                    break
            if decision.action is _Action.NOTHING:
                return
            _logger.info(
                "mcp values: applying a change",
                extra={
                    "extra_data": {
                        "executor_id": executor_id,
                        "server_id": server_id,
                        "action": decision.action.value,
                        "codes": sorted({issue.code for issue in state.issues}),
                    }
                },
            )
            if decision.action is _Action.ADOPT:
                await self._store(
                    row, connection, server, revision=server_revision(None, state.fingerprint)
                )
            elif decision.action is _Action.REPORT:
                await self._store(
                    row,
                    connection,
                    server,
                    warnings=decision.warnings,
                    failure=state.issues if state.issues and not decision.warnings else None,
                )
            else:
                self._delay_next(executor_id, server_id, _attempt(decision, state))
                if not replaces:
                    await self._change_old_executor(row, server, state, connection)
                elif decision.action is _Action.STOP:
                    await self._stop(row, connection, server, state)
                else:
                    await self._replace(row, connection, server, resolver)

    def _delay_next(self, executor_id: str, server_id: str, attempt: str) -> None:
        key = (executor_id, server_id)
        backoff = self._backoff.get(key)
        if backoff is None or backoff.attempt != attempt:
            backoff = self._backoff[key] = _Backoff(attempt)
        delay = min(_FIRST_RETRY_SECONDS * 2**backoff.attempts, _MAX_RETRY_SECONDS)
        backoff.attempts = min(backoff.attempts + 1, 10)
        # Slightly early, so an attempt due at the next check is not put off by its jitter.
        backoff.not_before = self._clock() + delay * 0.8

    async def _change_old_executor(
        self, row: Any, server: Any, state: ServerValueState, connection: Any
    ) -> None:
        """An executor that cannot replace one server: reload an HTTP client, else configure."""

        executor_id = str(row.executor_id)
        running = _server_status(row.runtime_metadata or {}, str(server.server_id))
        if (
            not state.issues
            and server.transport != "stdio"
            and (running is None or running.get("status") == "ready")
        ):
            outcome = await reload_mcp_server_credentials_locked(
                self._app, executor_id, str(server.server_id)
            )
            if outcome in {"applied", "unchanged"}:
                self._backoff.pop((executor_id, str(server.server_id)), None)
                return
            if outcome == "failed":
                refreshed = await self._settled_row(executor_id)
                if refreshed is not None:
                    await self._store(
                        refreshed, connection, server, warnings=[_kept_previous_values(None)]
                    )
                return
            if outcome != "full_reconfigure_required":
                return
        async with self._app.state.session_factory() as session:
            updated = await bump_executor_reconfigure_generation(
                session, executor_id, runtime_state="reconfiguring"
            )
            await session.commit()
        if updated:
            schedule_executor_reconfigure(self._app, executor_id)

    async def _stop(self, row: Any, connection: Any, server: Any, state: ServerValueState) -> None:
        server_id = str(server.server_id)
        await self._mark_unsettled(row, connection, server_id)
        result = await self._call(
            row,
            connection,
            {"server_id": server_id, "server": None, "message": state.issues[0].message},
        )
        if result.get("state") == "stopped":
            await self._publish(row, connection, server, result, failure=state.issues)

    async def _replace(
        self, row: Any, connection: Any, server: Any, resolver: ValueReferenceResolver
    ) -> None:
        server_id = str(server.server_id)
        runtime = await _resolve_executor_mcp_payload(
            row, self._app.state.providers, server_ids_override=[server_id], resolver=resolver
        )
        revision = applied_revision(runtime.metadata, server_id)
        if len(runtime.servers) != 1 or revision is None:
            # An OAuth server that needs a sign-in first.
            return
        await self._mark_unsettled(row, connection, server_id)
        try:
            result = await self._call(
                row,
                connection,
                {
                    "server_id": server_id,
                    "server": runtime.servers[0].model_dump(mode="json"),
                    "secrets": runtime.secrets,
                    "credential_revision": dict(revision),
                },
            )
        except BaseException as exc:
            if may_have_been_delivered(exc):
                runtime.record_uses(self._app.state.providers, [server_id])
            raise
        outcome = result.get("state")
        if outcome in {"applied", "unchanged", "failed"} or (
            outcome == "busy" and server.transport != "stdio"
        ):
            # An HTTP server got the value before its running calls kept it from being replaced.
            runtime.record_uses(self._app.state.providers, [server_id])
        if outcome in {"applied", "unchanged"}:
            self._backoff.pop((str(row.executor_id), server_id), None)
            await self._publish(row, connection, server, result)
        elif outcome == "busy":
            # Nothing was tried yet: calls were still running.
            self._backoff.pop((str(row.executor_id), server_id), None)
        elif outcome == "failed":
            warning = _kept_previous_values if result.get("running") else _did_not_start
            await self._publish(
                row, connection, server, result, warnings=[warning(result.get("message"))]
            )

    async def _mark_unsettled(self, row: Any, connection: Any, server_id: str) -> None:
        """Remember that the executor is about to be asked, until its answer is stored."""

        await self._persist(row, connection, with_unsettled(row.runtime_metadata, server_id, True))

    async def _call(self, row: Any, connection: Any, params: dict[str, Any]) -> dict[str, Any]:
        return dict(
            await connection.rpc_call(
                "executor.mcp.replace_server",
                {"config_version": int(row.applied_config_version or 0), **params},
                timeout=REPLACE_TIMEOUT_SECONDS,
                replay_safe=True,
            )
        )

    async def _publish(
        self,
        row: Any,
        connection: Any,
        server: Any,
        result: dict[str, Any],
        *,
        warnings: Sequence[MCPValueIssue] = (),
        failure: Sequence[MCPValueIssue] | None = None,
    ) -> None:
        """Store the runtime an executor reported after a replacement or a stop."""

        server_id = str(server.server_id)
        previous = with_unsettled(row.runtime_metadata, server_id, False)
        reported = _sanitize_configure_result_runtime_metadata(
            result.get("runtime_metadata"), received_at=datetime.now(UTC)
        )
        reported_servers = list(reported.get("mcp_servers") or [])
        known = {item.get("server_id") for item in reported_servers} | {server_id}
        metadata = {
            **previous,
            **reported,
            # The executor does not know the servers the controller left out.
            "mcp_servers": [
                *(
                    item
                    for item in previous.get("mcp_servers") or []
                    if isinstance(item, dict) and item.get("server_id") not in known
                ),
                *reported_servers,
            ],
            "warnings": _merged_warnings(previous, reported, str(server.name)),
            MCP_REVISIONS_KEY: _reported_mcp_revisions(row, result),
        }
        _show(metadata, server, warnings=warnings, failure=failure)
        await publish_mcp_runtime_change(
            self._app,
            row,
            connection,
            result,
            runtime_metadata=metadata,
            version=int(row.applied_config_version or 0),
        )

    async def _store(
        self,
        row: Any,
        connection: Any,
        server: Any,
        *,
        revision: Mapping[str, Any] | None = None,
        warnings: Sequence[MCPValueIssue] = (),
        failure: Sequence[MCPValueIssue] | None = None,
    ) -> None:
        """Change only what is stored and shown about one server; the executor did nothing."""

        metadata = dict(row.runtime_metadata or {})
        if revision is not None:
            metadata[MCP_REVISIONS_KEY] = {
                **(metadata.get(MCP_REVISIONS_KEY) or {}),
                str(server.server_id): dict(revision),
            }
        _show(metadata, server, warnings=warnings, failure=failure)
        await self._persist(row, connection, metadata)

    async def _persist(self, row: Any, connection: Any, metadata: dict[str, Any]) -> None:
        await _persist_runtime_state(
            self._app,
            str(row.executor_id),
            connection=connection,
            runtime_state=str(row.runtime_state),
            applied_config_version=int(row.applied_config_version or 0),
            runtime_metadata=metadata,
        )


def _merged_warnings(
    previous: Mapping[str, Any], reported: Mapping[str, Any], server_name: str
) -> list[str]:
    fresh = [str(item) for item in reported.get("warnings") or []]
    kept = [
        str(item)
        for item in previous.get("warnings") or []
        if not str(item).startswith(f"MCP server {server_name} ") and str(item) not in fresh
    ]
    return [*kept, *fresh][:10]


def _show(
    metadata: dict[str, Any],
    server: Any,
    *,
    warnings: Sequence[MCPValueIssue],
    failure: Sequence[MCPValueIssue] | None,
) -> None:
    """Set the value warnings of one server and, with ``failure``, its status."""

    server_id = str(server.server_id)
    shown = dict(metadata.get(MCP_VALUE_WARNINGS_KEY) or {})
    if warnings:
        shown[server_id] = [issue.as_dict() for issue in warnings]
    else:
        shown.pop(server_id, None)
    metadata[MCP_VALUE_WARNINGS_KEY] = shown
    if failure is None:
        return
    metadata["mcp_servers"] = [
        *(
            item
            for item in metadata.get("mcp_servers") or []
            if not (isinstance(item, dict) and item.get("server_id") == server_id)
        ),
        value_failure_status(server, failure),
    ]
    metadata["warnings"] = [
        *_merged_warnings(metadata, {}, str(server.name)),
        value_failure_warning(server, failure),
    ][:10]


def _kept_previous_values(reason: Any) -> MCPValueIssue:
    detail = f" {reason}" if isinstance(reason, str) and reason else ""
    return MCPValueIssue(
        field=_VALUES_FIELD,
        code=ROTATION_FAILED,
        message=(
            "A stored value of this server changed, but it could not connect with the new value "
            f"and still uses the previous one.{detail}"
        )[:500],
        severity="warning",
    )


def _did_not_start(reason: Any) -> MCPValueIssue:
    detail = f" {reason}" if isinstance(reason, str) and reason else ""
    return MCPValueIssue(
        field=_VALUES_FIELD,
        code=ROTATION_FAILED,
        message=f"The server did not start with the changed value.{detail}"[:500],
    )
