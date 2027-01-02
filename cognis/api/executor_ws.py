"""WebSocket endpoint for remote executor connections."""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.ext.asyncio import async_sessionmaker
from starlette.websockets import WebSocket, WebSocketDisconnect

from cognis.api.executor_runtime import (
    cancel_executor_mcp_retries,
    check_mcp_values_soon,
    negotiate_ready_capabilities,
    normalize_mcp_revisions,
    persist_executor_call_snapshot,
    persist_executor_harness_runtimes,
    persist_executor_resource_snapshot,
    reconcile_executor,
    schedule_mcp_credential_reload,
)
from cognis.api.mcp_policy import invalid_mcp_config_reason
from cognis.core.executor_connection_ownership import ExecutorConnectionOwnership
from cognis.core.executor_policy import is_executor_type_allowed, load_executor_policy
from cognis.core.executor_token_locks import executor_token_lock
from cognis.core.harness_executors import normalize_harness_runtimes
from cognis.core.mcp_credentials import (
    BEARER_VALUE_FIELD,
    binding_needs_fingerprint,
    executor_supports_mcp_credentials,
    mcp_credential_issue,
    mcp_credential_revision,
    resolve_mcp_credential,
)
from cognis.core.mcp_oauth import MCPOAuthError, oauth_required_mcp_status
from cognis.core.mcp_values import (
    MCP_REVISIONS_KEY,
    ExecutorMCPRuntime,
    MCPRevision,
    MCPValueIssue,
    resolve_mcp_server_values,
    server_revision,
    value_failure_status,
    value_failure_warning,
    values_fingerprint,
)
from cognis.core.runtime import REPORTED_ENVIRONMENT_KEYS
from cognis.core.value_references import ResolvedValue, ValueReferenceResolver
from cognis.logging import get_logger
from cognis.models.credential import (
    CredentialAccessError,
    CredentialResolution,
    SourceConfirmation,
)
from cognis.models.executor_calls import normalize_executor_call_snapshot
from cognis.models.executor_resources import (
    ExecutorResourceSnapshot,
    normalize_executor_resource_snapshot,
)
from cognis.models.runtime_capabilities import normalize_runtime_capability_report
from cognis.models.tool import (
    INFERENCE_EXECUTOR_MODE,
    MCP_SERVER_IDS_KEY,
    ExecutorCapabilities,
    MCPAuthConfig,
    MCPServerConfig,
    effective_mcp_auth_config,
)
from cognis.ownership import is_shared_owner_email
from cognis.providers.credentials.external import BUILTIN_SOURCE
from cognis.providers.executor.websocket import WebSocketExecutorProvider
from cognis.providers.llm.harness_contracts import HARNESS_RUNTIMES_KEY
from cognis.store.queries import (
    get_executor_row,
    get_mcp_server,
    get_setting_value,
)

_logger = get_logger(__name__)

_AUTH_TIMEOUT_SECONDS = 30


@dataclass(frozen=True, slots=True)
class _ValidatedExecutor:
    claims: dict[str, Any]
    row: Any
    token_version: int


class _ExecutorValidationError(Exception):
    def __init__(self, code: int, message: str, close_code: int, close_reason: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.close_code = close_code
        self.close_reason = close_reason


def _coerce_positive_int(value: Any, default: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default
    return max(1, parsed)


def _runtime_authorization_challenge(row: Any, server_id: str) -> dict[str, str] | None:
    runtime_metadata = getattr(row, "runtime_metadata", None)
    if not isinstance(runtime_metadata, dict):
        return None
    server_statuses = runtime_metadata.get("mcp_servers")
    if not isinstance(server_statuses, list):
        return None
    for status in reversed(server_statuses):
        if not isinstance(status, dict) or status.get("server_id") != server_id:
            continue
        challenge = status.get("authorization_challenge")
        if not isinstance(challenge, dict):
            continue
        safe_challenge = {
            key: value
            for key, value in challenge.items()
            if key in {"scope", "resource_metadata", "authorization_uri", "issuer", "error"}
            and isinstance(value, str)
        }
        return safe_challenge or None
    return None


async def handle_executor_websocket(
    ws: WebSocket,
    ws_provider: WebSocketExecutorProvider,
    providers: Any,
    session_factory: async_sessionmaker[Any],
) -> None:
    """Handle a remote executor connection and onboard it from controller state."""
    await ws.accept()

    try:
        first_msg = await asyncio.wait_for(ws.receive_json(), timeout=_AUTH_TIMEOUT_SECONDS)
    except (TimeoutError, WebSocketDisconnect):
        await _close_ws(ws, 4408, "Authentication timeout")
        return

    method = first_msg.get("method")
    params = first_msg.get("params", {})
    msg_id = first_msg.get("id")
    if not isinstance(params, dict):
        params = {}
    token = params.get("token")
    if method not in {"executor.ready", "executor.probe"} or not token:
        await _close_ws(ws, 4400, "First message must be executor.ready with token")
        return

    policy = await load_executor_policy(session_factory)
    try:
        validated = await _validate_executor_authentication(
            session_factory,
            providers,
            token,
            policy,
            allow_legacy_expired=method == "executor.ready",
        )
    except _ExecutorValidationError as exc:
        await _send_error(ws, msg_id, exc.code, exc.message)
        await _close_ws(ws, exc.close_code, exc.close_reason)
        return

    if method == "executor.probe":
        await ws.send_json(
            {
                "jsonrpc": "2.0",
                "result": {
                    "status": "authenticated",
                    "executor_id": str(validated.row.executor_id),
                },
                "id": msg_id,
            }
        )
        await _close_ws(ws, 1000, "Probe complete")
        return

    row = validated.row
    executor_id = str(row.executor_id)
    token_version = validated.token_version
    ownership: ExecutorConnectionOwnership = ws.app.state.executor_connection_ownership
    async with executor_token_lock(executor_id):
        try:
            connection_owner = await ownership.takeover_validated(
                executor_id,
                token_version=token_version,
            )
        except Exception:
            _logger.warning(
                "executor_ws: failed to acquire executor connection ownership",
                extra={"extra_data": {"executor_id": executor_id}},
                exc_info=True,
            )
            await _send_error(ws, msg_id, -32007, "Executor ownership unavailable")
            await _close_ws(ws, 1011, "Executor ownership unavailable")
            return
        if connection_owner is None:
            await _send_error(ws, msg_id, -32004, "Executor not found or disabled")
            await _close_ws(ws, 4403, "Executor unavailable")
            return

        _logger.info(
            "executor_ws: registering executor %s (type=%s, owner=%s)",
            executor_id,
            row.executor_type,
            row.owner_email,
        )
        ready_snapshot = normalize_executor_resource_snapshot(params.get("resource_snapshot"))
        ready_call_snapshot = normalize_executor_call_snapshot(params.get("call_snapshot"))
        ready_received_at = datetime.now(UTC)
        ready_runtime_metadata = _ready_runtime_metadata(
            row,
            environment=params.get("environment"),
            platform=params.get("platform"),
            resource_snapshot=ready_snapshot,
            mcp_credential_revisions=params.get("mcp_credential_revisions"),
            observed_capabilities=params.get("observed_capabilities"),
            harness_runtimes=params.get(HARNESS_RUNTIMES_KEY),
            executor_mode=params.get("executor_mode"),
            received_at=ready_received_at,
        )
        conn = ws_provider.register_connection(
            executor_id,
            ws,
            ExecutorCapabilities(),
            ready=False,
            connection_owner=connection_owner,
            start_receiver=False,
            metadata=_executor_connection_metadata(
                labels=row.labels or {},
                environment=ready_runtime_metadata.get("environment"),
                platform=ready_runtime_metadata.get("platform") or {},
                resource_snapshot=ready_snapshot,
                status=row.status,
                owner_email=row.owner_email,
            ),
        )
        if ready_call_snapshot is not None:
            conn.executor_instance_id = ready_call_snapshot.executor_instance_id
            ready_runtime_metadata["call_snapshot"] = ready_call_snapshot.model_dump(mode="json")
            ready_runtime_metadata["call_snapshot_received_at"] = ready_received_at.isoformat()

        async def _heartbeat_received(received_at: datetime) -> bool:
            return bool(
                await ownership.renew_from_heartbeat(
                    connection_owner,
                    heartbeat_received_at=received_at,
                )
            )

        conn.register_heartbeat_callback(_heartbeat_received)

        async def _ownership_is_current() -> bool:
            return bool(await ownership.is_current(connection_owner))

        conn.register_ownership_check_callback(_ownership_is_current)

        async def _dispatch_owned_callback(
            owner: Any,
            callback: Any,
            *args: Any,
        ) -> bool:
            return bool(await ownership.run_callback_if_current(owner, callback, *args))

        conn.register_owned_callback_dispatcher(_dispatch_owned_callback)

        async def _dispatch_owned_effect(owner: Any, effect: Any) -> bool:
            return bool(await ownership.apply_effect_if_current(owner, effect))

        conn.register_owned_effect_dispatcher(_dispatch_owned_effect)

        async def _resource_snapshot_received(
            _owner: Any,
            callback_executor_id: str,
            payload: dict[str, Any],
        ) -> None:
            try:
                await persist_executor_resource_snapshot(
                    ws.app,
                    callback_executor_id,
                    payload,
                    connection=conn,
                )
            except Exception:
                _logger.debug(
                    "executor_ws: failed to persist resource snapshot",
                    extra={"extra_data": {"executor_id": callback_executor_id}},
                    exc_info=True,
                )

        conn.register_resource_snapshot_callback(_resource_snapshot_received)

        async def _call_snapshot_received(
            _owner: Any,
            callback_executor_id: str,
            payload: dict[str, Any],
        ) -> None:
            await persist_executor_call_snapshot(
                ws.app,
                callback_executor_id,
                payload,
                connection=conn,
            )

        async def _harness_runtimes_received(
            _owner: Any,
            callback_executor_id: str,
            payload: dict[str, Any],
        ) -> None:
            await persist_executor_harness_runtimes(
                ws.app,
                callback_executor_id,
                payload,
                connection=conn,
            )

        message_transport = conn.negotiate_message_transport(params.get("message_transport"))
        for flag, granted in negotiate_ready_capabilities(params).items():
            setattr(conn.capabilities, flag, granted)
        conn.register_call_snapshot_callback(_call_snapshot_received)
        conn.register_harness_runtimes_callback(_harness_runtimes_received)
        conn.start_receiver()

    # Acknowledge executor.ready before sending executor.configure.
    # The runner waits for this response before entering the normal
    # message loop that can process controller-initiated RPC requests.
    await ws.send_json(
        {
            "jsonrpc": "2.0",
            "result": {
                "status": "registered",
                "executor_id": executor_id,
                "message_transport": message_transport,
            },
            "id": msg_id,
        }
    )

    # Reset DB runtime_state so reconcile_executor() does not hit the fast
    # path that skips sending executor.configure.  After a controller crash
    # the DB may still show "active" with applied == desired, but the
    # freshly-reconnected executor has _configured=False and needs a full
    # configure handshake.
    #
    # Exception: an executor process that reports it is still configured at the
    # controller's desired version can resume immediately. That keeps reconnects
    # cheap on unstable links (mobile/NAT) instead of forcing a full
    # reconfigure for every network blip.
    resume_state = _fast_resume_runtime_state(params)
    if resume_state is not None:
        async with session_factory() as session:
            current = await get_executor_row(session, executor_id, defer_observed_tools=True)
        desired_version = int(getattr(current, "desired_config_version", 0) or 0)
        applied_version = int(getattr(current, "applied_config_version", 0) or 0)
        reported_version = int(params.get("config_version") or 0)
        # Resume only when the executor, the desired config and the persisted
        # applied config all agree. Otherwise reconcile must run normally so a
        # pending configuration change is still delivered.
        if not (
            desired_version >= 1
            and reported_version == desired_version
            and applied_version == desired_version
        ):
            resume_state = None
    async with session_factory() as session:
        await ownership.update_runtime_state(
            session,
            connection_owner,
            runtime_state=resume_state or "offline",
            runtime_metadata=ready_runtime_metadata,
            last_observed_at=ready_received_at if ready_snapshot is not None else None,
        )
        await session.commit()
    if resume_state is not None:
        _logger.info(
            "executor_ws: executor %s fast-resumed at config v%s (%s)",
            executor_id,
            params.get("config_version"),
            resume_state,
        )

    _logger.info("executor_ws: executor %s registered, starting reconcile", executor_id)
    try:
        configure_ok = await reconcile_executor(ws.app, executor_id, connection=conn)
    except Exception:
        _logger.warning(
            "executor_ws: executor %s configuration failed",
            executor_id,
            exc_info=True,
        )
        configure_ok = False
        async with session_factory() as session:
            current = await get_executor_row(session, executor_id, defer_observed_tools=True)
            if current is not None and current.runtime_state == "reconfiguring":
                await ownership.update_runtime_state(
                    session,
                    connection_owner,
                    runtime_state="blocked",
                )
                await session.commit()

    async with session_factory() as session:
        row = await get_executor_row(session, executor_id, defer_observed_tools=True)
    runtime_state = getattr(row, "runtime_state", "offline") if row is not None else "offline"
    _logger.info(
        "executor_ws: executor %s post-configure state: %s (configure_ok=%s)",
        executor_id,
        runtime_state,
        configure_ok,
    )
    local_model_reconciler = getattr(ws.app.state, "local_model_reconciler", None)
    if local_model_reconciler is not None and configure_ok:
        local_model_runtime_manager = getattr(
            ws.app.state,
            "local_model_runtime_manager",
            None,
        )
        if local_model_runtime_manager is not None:
            await local_model_runtime_manager.executor_connected(executor_id)
        local_model_reconciler.trigger(executor_id=executor_id)
    if configure_ok and runtime_state in {"active", "degraded"}:
        ws_provider.schedule_browser_terminal_flush(executor_id)
        configured_server_ids = (getattr(row, "config", None) or {}).get(MCP_SERVER_IDS_KEY, [])
        if isinstance(configured_server_ids, list):
            for configured_server_id in configured_server_ids:
                if isinstance(configured_server_id, str) and configured_server_id:
                    schedule_mcp_credential_reload(
                        ws.app,
                        executor_id,
                        configured_server_id,
                    )
        # A value may have changed while the executor was away.
        check_mcp_values_soon(ws.app, executor_id=executor_id)

    # Start any channel accounts assigned to this executor
    channel_manager = getattr(ws.app.state, "channel_manager", None)
    if channel_manager is not None and configure_ok and runtime_state in {"active", "degraded"}:
        try:
            await channel_manager.start_executor_channels(executor_id, conn)
        except Exception:
            _logger.warning(
                "executor_ws: failed to start executor channels",
                extra={"extra_data": {"executor_id": executor_id}},
                exc_info=True,
            )

    _logger.info("executor_ws: executor %s ready, entering connection loop", executor_id)
    try:
        await conn.wait_until_closed()
    except Exception:
        _logger.debug(
            "executor_ws: executor %s connection ended",
            executor_id,
            exc_info=True,
        )
    finally:
        await cancel_executor_mcp_retries(ws.app, executor_id, conn)
        is_current = ws_provider.owns_connection(executor_id, conn) and await ownership.is_current(
            connection_owner
        )
        _logger.info(
            "executor_ws: executor %s disconnected (is_current=%s)",
            executor_id,
            is_current,
            extra={
                "extra_data": {
                    "executor_id": executor_id,
                    "is_current": is_current,
                    **conn.close_metadata,
                }
            },
        )
        # Clean up executor-hosted channel adapters before unregistering
        if channel_manager is not None and is_current:
            try:
                await channel_manager.stop_executor_channels(executor_id)
            except Exception:
                _logger.warning(
                    "executor_ws: failed to stop executor channels on disconnect",
                    extra={"extra_data": {"executor_id": executor_id}},
                    exc_info=True,
                )
        local_model_runtime_manager = getattr(
            ws.app.state,
            "local_model_runtime_manager",
            None,
        )
        if local_model_runtime_manager is not None and is_current:
            with contextlib.suppress(Exception):
                await local_model_runtime_manager.executor_disconnected(executor_id)
        ws_provider.unregister_connection(executor_id, conn)
        if is_current:
            async with session_factory() as session:
                current = await get_executor_row(session, executor_id, defer_observed_tools=True)
                next_state = "offline"
                if (
                    current is not None
                    and current.desired_config_version != current.applied_config_version
                ):
                    next_state = "stale"
                await ownership.update_runtime_state(
                    session,
                    connection_owner,
                    runtime_state=next_state,
                    last_observed_at=datetime.now(UTC),
                )
                await session.commit()
            await ownership.release(connection_owner)
            from cognis.api.executor_monitor import publish_executor_monitor_change

            await publish_executor_monitor_change(ws.app, executor_id)


async def _resolve_executor_mcp_payload(
    row: Any,
    providers: Any,
    *,
    server_ids_override: list[str] | None = None,
    resolver: ValueReferenceResolver | None = None,
    confirm: bool = False,
) -> ExecutorMCPRuntime:
    """Resolve the MCP servers assigned to an executor, with their values.

    A server whose values cannot be resolved is left out with a status that says why; none of
    its values are sent. ``confirm`` is for the resolver when the caller has none of its own.
    """

    configured_server_ids = (row.config or {}).get(MCP_SERVER_IDS_KEY, [])
    if not isinstance(configured_server_ids, list):
        configured_server_ids = []
    if server_ids_override is None:
        server_ids = configured_server_ids
    else:
        configured = {
            str(server_id)
            for server_id in configured_server_ids
            if isinstance(server_id, str) and server_id
        }
        server_ids = [
            server_id for server_id in server_ids_override if str(server_id) in configured
        ]
    if not isinstance(server_ids, list) or not server_ids:
        return ExecutorMCPRuntime()

    runtime = ExecutorMCPRuntime(owner_email=str(row.owner_email or ""))
    if resolver is None:
        resolver = ValueReferenceResolver(
            secrets=getattr(providers, "secrets", None),
            credentials=getattr(providers, "credentials", None),
            confirm=confirm,
        )
    servers = runtime.servers
    skipped_statuses: list[dict[str, Any]] = []
    warnings: list[str] = []
    credential_revisions: dict[str, MCPRevision] = {}
    mcp_rows: list[tuple[Any, Any]] = []
    async with providers._session_factory() as session:
        tool_timeout_raw = await get_setting_value(session, "mcp.tool_timeout_seconds", 300)
        connect_timeout_raw = await get_setting_value(session, "mcp.connect_timeout_seconds", 15)
        tool_timeout = _coerce_positive_int(tool_timeout_raw, 300)
        connect_timeout = _coerce_positive_int(connect_timeout_raw, 15)
        for server_id in server_ids:
            mcp_row = await get_mcp_server(
                session,
                str(server_id),
                owner_email=row.owner_email,
                include_shared=True,
            )
            if mcp_row is not None and mcp_row.status == "active":
                mcp_rows.append((server_id, mcp_row))

    # The session is closed: a vault or an authorization server can wait on the network.
    for server_id, mcp_row in mcp_rows:
        invalid_reason = invalid_mcp_config_reason(
            transport=mcp_row.transport,
            command=mcp_row.command,
            url=mcp_row.url,
            env=mcp_row.env,
            headers=mcp_row.headers,
            auth_config=mcp_row.auth_config,
        )
        if invalid_reason is not None:
            _logger.warning(
                "Skipping invalid MCP server config",
                extra={"extra_data": {"server_id": server_id, "reason": invalid_reason}},
            )
            continue
        state = await resolve_server_value_state(row, mcp_row, providers, resolver)
        headers = state.headers
        auth_config = state.auth_config
        base_revision = state.token_revision
        if state.issues:
            runtime.issues[str(server_id)] = list(state.issues)
            skipped_statuses.append(value_failure_status(mcp_row, state.issues))
            warnings.append(value_failure_warning(mcp_row, state.issues))
            _logger.warning(
                "Skipping MCP server without its values",
                extra={
                    "extra_data": {
                        "server_id": server_id,
                        "codes": sorted({issue.code for issue in state.issues}),
                    }
                },
            )
            continue
        oauth_service = getattr(providers, "mcp_oauth_service", None) or getattr(
            providers, "_mcp_oauth_service", None
        )
        if auth_config.type == "oauth2" and (oauth_service is None or not row.owner_email):
            warning = (
                f"MCP server {mcp_row.name} requires OAuth authorization, "
                "but no OAuth context is available."
            )
            warnings.append(warning)
            skipped_statuses.append(
                oauth_required_mcp_status(
                    server_id=server_id,
                    server_name=mcp_row.name,
                    reason="oauth_context_unavailable",
                )
            )
            _logger.warning(
                "Skipping OAuth MCP server without OAuth context",
                extra={
                    "extra_data": {
                        "server_id": server_id,
                        "server_name": mcp_row.name,
                        "has_oauth_service": oauth_service is not None,
                        "has_owner_email": bool(row.owner_email),
                    }
                },
            )
            continue
        if auth_config.type == "oauth2" and oauth_service is not None and row.owner_email:
            try:
                result = await oauth_service.inject_authorization_header(
                    user_email=row.owner_email,
                    server=mcp_row,
                    headers={k: v for k, v in headers.items() if k.lower() != "authorization"},
                    authorization_challenge=_runtime_authorization_challenge(
                        row,
                        str(server_id),
                    ),
                    # Reconciliation must not replace an OAuth flow the user is completing.
                    start_authorization_if_required=False,
                )
            except MCPOAuthError as exc:
                warning = (
                    f"MCP server {mcp_row.name} requires OAuth authorization, "
                    "but authorization metadata could not be resolved."
                )
                warnings.append(warning)
                skipped_statuses.append(
                    oauth_required_mcp_status(
                        server_id=server_id,
                        server_name=mcp_row.name,
                        reason=str(exc)[:240],
                    )
                )
                _logger.warning(
                    "Skipping OAuth MCP server with unresolved authorization metadata",
                    extra={
                        "extra_data": {
                            "server_id": server_id,
                            "server_name": mcp_row.name,
                            "reason": str(exc)[:240],
                        }
                    },
                )
                continue
            if result.authorization_required:
                warning = (
                    f"MCP server {mcp_row.name} requires OAuth authorization before "
                    "tools can be discovered."
                )
                warnings.append(warning)
                skipped_statuses.append(
                    oauth_required_mcp_status(
                        server_id=server_id,
                        server_name=mcp_row.name,
                        reason=result.reason,
                        transaction_id=result.transaction_id,
                        authorization_url=result.authorization_url,
                        flow=result.flow,
                        verification_uri=result.verification_uri,
                        verification_uri_complete=result.verification_uri_complete,
                        user_code=result.user_code,
                        callback_mode=result.callback_mode,
                        oauth_executor_id=result.oauth_executor_id,
                        oauth_executor_name=result.oauth_executor_name,
                        redirect_uri=result.redirect_uri,
                        instructions=result.instructions,
                        scopes=result.scopes,
                        resource=result.resource,
                    )
                )
                _logger.warning(
                    "OAuth MCP server requires authorization",
                    extra={
                        "extra_data": {
                            "server_id": server_id,
                            "reason": result.reason,
                            "transaction_id": result.transaction_id,
                        }
                    },
                )
                continue
            headers = result.headers
            auth_config = MCPAuthConfig(type="static_headers")
            if result.token_id and result.token_version is not None:
                base_revision = {
                    "token_id": result.token_id,
                    "token_version": result.token_version,
                }
        servers.append(
            MCPServerConfig(
                name=mcp_row.name,
                transport=mcp_row.transport,
                command=mcp_row.command,
                url=mcp_row.url,
                args=mcp_row.args or [],
                env=state.env,
                headers=headers,
                auth_config=auth_config,
                timeout_seconds=max(int(mcp_row.timeout_seconds or 0), tool_timeout),
                connect_timeout_seconds=connect_timeout,
                server_id=mcp_row.server_id,
                called_by_controller=state.auth_config.type == "oauth2",
            )
        )
        runtime.secrets.update(state.secrets)
        revision = server_revision(base_revision, state.fingerprint)
        if revision is not None:
            credential_revisions[str(server_id)] = revision
        if state.delivered:
            runtime.uses[str(server_id)] = list(state.delivered)

    metadata = runtime.metadata
    if skipped_statuses:
        metadata["mcp_servers"] = skipped_statuses
    if warnings:
        metadata["warnings"] = warnings
    if credential_revisions:
        metadata[MCP_REVISIONS_KEY] = credential_revisions
    return runtime


@dataclass(frozen=True)
class ServerValueState:
    """The values of one MCP server as they are now, or why some of them are missing."""

    env: dict[str, str]
    headers: dict[str, str] = field(repr=False)
    secrets: dict[str, str] = field(repr=False)
    auth_config: MCPAuthConfig
    issues: tuple[MCPValueIssue, ...]
    delivered: tuple[ResolvedValue, ...] = field(repr=False)
    # The bearer binding without the fingerprint; an OAuth token is added by the caller.
    token_revision: MCPRevision | None
    fingerprint: str | None

    @property
    def transient(self) -> bool:
        """Whether every issue can pass by itself, so a running process keeps its values."""

        return bool(self.issues) and all(issue.transient for issue in self.issues)


async def resolve_server_value_state(
    row: Any, mcp_row: Any, providers: Any, resolver: ValueReferenceResolver
) -> ServerValueState:
    """Read the stored values of ``mcp_row`` for the executor ``row``.

    Used to build a configuration and to check whether a value changed, so both always agree.
    Reading is not reported to a vault; see ``ExecutorMCPRuntime.record_uses``.
    """

    credentials = getattr(providers, "credentials", None)
    values = await resolve_mcp_server_values(
        mcp_row, executor_owner_email=str(row.owner_email or ""), resolver=resolver
    )
    issues = list(values.issues)
    delivered = list(values.references)
    headers = values.headers
    auth_config = effective_mcp_auth_config(mcp_row.auth_config, mcp_row.headers)
    token_revision: MCPRevision | None = None
    fingerprinted = bool(delivered)
    if auth_config.type == "credential_bearer":
        try:
            resolved = await _resolve_bearer(
                row, mcp_row, providers, auth_config, confirm=resolver.confirmation
            )
        except CredentialAccessError as exc:
            issues.append(mcp_credential_issue(exc))
        else:
            headers = {**headers, "Authorization": f"Bearer {resolved.value}"}
            token_revision = mcp_credential_revision(mcp_row, resolved)
            auth_config = MCPAuthConfig(type="static_headers")
            fingerprinted = binding_needs_fingerprint(
                mcp_row, resolved.linked_source or BUILTIN_SOURCE
            )
            delivered.append(
                (BEARER_VALUE_FIELD, ResolvedValue(text=str(resolved.value), resolution=resolved))
            )
    return ServerValueState(
        env=values.env,
        headers=headers,
        secrets={} if issues else values.secrets,
        auth_config=auth_config,
        issues=tuple(issues),
        delivered=() if issues else tuple(value for _, value in delivered),
        token_revision=token_revision,
        fingerprint=(
            values_fingerprint(
                credentials,
                str(mcp_row.server_id),
                [(name, value.text) for name, value in delivered],
            )
            if fingerprinted and not issues
            else None
        ),
    )


async def _resolve_bearer(
    row: Any,
    mcp_row: Any,
    providers: Any,
    auth_config: MCPAuthConfig,
    *,
    confirm: SourceConfirmation | None,
) -> CredentialResolution:
    websocket_provider = getattr(getattr(providers, "executor", None), "websocket", None)
    connection = (
        websocket_provider.get_connection(getattr(row, "executor_id", None))
        if websocket_provider is not None
        else None
    )
    if not executor_supports_mcp_credentials(getattr(connection, "capabilities", None)):
        raise CredentialAccessError(
            "mcp_credential_executor_upgrade_required",
            "Executor must support credential bearer binding enforcement.",
        )
    _require_valid_binding(mcp_row, auth_config)
    if mcp_row.owner_email != row.owner_email:
        raise CredentialAccessError("mcp_credential_denied", "Owner mismatch.")
    return await resolve_mcp_credential(
        session_factory=providers._session_factory,
        credentials=getattr(providers, "credentials", None),
        owner_email=row.owner_email,
        auth=auth_config,
        confirm=confirm,
    )


def _require_valid_binding(mcp_row: Any, auth_config: MCPAuthConfig) -> None:
    """Refuse a stored bearer binding whose transport, URL or headers are not allowed."""

    valid = True
    try:
        MCPServerConfig(
            name=mcp_row.name,
            transport=mcp_row.transport,
            url=mcp_row.url,
            headers=mcp_row.headers or {},
            auth_config=auth_config,
        )
    except ValueError:
        valid = False
    if not valid:
        raise CredentialAccessError(
            "mcp_credential_invalid_config", "MCP credential binding is not valid."
        )


async def _validate_executor_authentication(
    session_factory: async_sessionmaker[Any],
    providers: Any,
    token: str,
    policy: Any,
    *,
    allow_legacy_expired: bool,
) -> _ValidatedExecutor:
    """Authenticate a token and validate its executor without changing state."""

    try:
        claims = providers.auth.verify_executor_token(token)
    except Exception as exc:
        raise _ExecutorValidationError(
            -32000,
            "Authentication failed",
            4401,
            "Invalid token",
        ) from exc
    if not isinstance(claims, dict):
        raise _ExecutorValidationError(-32000, "Authentication failed", 4401, "Invalid token")

    executor_id = str(claims.get("sub", "")).strip()
    if not executor_id:
        raise _ExecutorValidationError(
            -32000,
            "Executor token is missing subject",
            4401,
            "Invalid token",
        )

    async with session_factory() as session:
        row = await get_executor_row(session, executor_id, defer_observed_tools=True)
    if row is None:
        raise _ExecutorValidationError(-32004, "Executor not found", 4404, "Executor not found")
    if (
        (not allow_legacy_expired or getattr(row, "executor_type", None) != "websocket")
        and claims.get("exp") is not None
        and _executor_token_expired(claims)
    ):
        raise _ExecutorValidationError(-32000, "Authentication failed", 4401, "Invalid token")
    if getattr(row, "executor_type", None) != "websocket":
        raise _ExecutorValidationError(
            -32004,
            "Executor is not a WebSocket executor",
            4403,
            "Executor unavailable",
        )

    token_version = _executor_token_version(claims)
    expected_token_version = int(getattr(row, "token_version", 0) or 0)
    if token_version != expected_token_version:
        raise _ExecutorValidationError(
            -32000,
            "Executor token has been revoked",
            4401,
            "Invalid token",
        )
    if row.status != "active":
        raise _ExecutorValidationError(-32005, "Executor is inactive", 4403, "Executor inactive")
    if not is_executor_type_allowed(row.executor_type, policy):
        raise _ExecutorValidationError(
            -32006,
            "Executor type is disabled by policy",
            4403,
            "Executor type disabled",
        )
    return _ValidatedExecutor(claims=claims, row=row, token_version=token_version)


async def _close_ws(ws: WebSocket, code: int, reason: str) -> None:
    with contextlib.suppress(Exception):
        await ws.close(code=code, reason=reason)


def _executor_token_version(claims: dict[str, Any]) -> int:
    try:
        return int(claims.get("etv", 0) or 0)
    except (TypeError, ValueError):
        return -1


def _executor_token_expired(claims: dict[str, Any]) -> bool:
    try:
        exp = int(claims["exp"])
    except (KeyError, TypeError, ValueError):
        return True
    return exp <= int(datetime.now(UTC).timestamp())


def _fast_resume_runtime_state(params: dict[str, Any]) -> str | None:
    """Return the resumable runtime state an executor reports, if trustworthy.

    Only an executor process that is still configured may resume without a
    fresh ``executor.configure``. The caller additionally verifies that the
    reported config version matches the controller's desired version.
    """

    if params.get("configured") is not True:
        return None
    if int(params.get("config_version") or 0) < 1:
        return None
    runtime_state = params.get("runtime_state")
    if runtime_state not in {"active", "degraded"}:
        return None
    return str(runtime_state)


def _executor_connection_metadata(
    *,
    labels: dict[str, Any],
    environment: Any,
    platform: dict[str, Any],
    resource_snapshot: ExecutorResourceSnapshot | None,
    status: str,
    owner_email: str | None,
) -> dict[str, Any]:
    metadata: dict[str, Any] = {
        "labels": labels,
        "platform": platform,
        "status": status,
        "owner_email": owner_email,
        "shared": is_shared_owner_email(owner_email),
    }
    if isinstance(environment, dict):
        metadata["environment"] = environment
    if resource_snapshot is not None:
        metadata["resource_snapshot"] = resource_snapshot.model_dump(
            mode="json",
            exclude={"freshness"},
        )
    return metadata


def _ready_runtime_metadata(
    row: Any,
    *,
    environment: Any,
    platform: Any,
    resource_snapshot: ExecutorResourceSnapshot | None,
    mcp_credential_revisions: Any = None,
    observed_capabilities: Any = None,
    harness_runtimes: Any = None,
    executor_mode: Any = None,
    received_at: datetime,
) -> dict[str, Any]:
    """Merge authenticated ready metadata without losing prior runtime state."""

    metadata = dict(getattr(row, "runtime_metadata", None) or {})
    # Not merged: an executor that reports nothing hosts nothing.
    metadata[HARNESS_RUNTIMES_KEY] = normalize_harness_runtimes(harness_runtimes)
    # The host's mode, recorded as soon as it is announced, so a failed configure cannot
    # leave an inference-only executor looking like one that runs tools.
    capabilities = metadata.get("capabilities")
    metadata["capabilities"] = {
        **(capabilities if isinstance(capabilities, dict) else {}),
        "inference_only": executor_mode == INFERENCE_EXECUTOR_MODE,
    }
    if isinstance(environment, dict):
        # ``isolation`` is the executor's own report, kept for telemetry
        # (reported_isolation); policy reads only the admin's record.
        metadata["environment"] = {
            key: value[:1024]
            for key, value in environment.items()
            if key in REPORTED_ENVIRONMENT_KEYS and isinstance(value, str)
        }
    if isinstance(platform, dict):
        metadata["platform"] = {
            key: value[:128]
            for key, value in platform.items()
            if key in {"os", "arch", "python"} and isinstance(value, str)
        }
    if resource_snapshot is not None:
        previous_snapshot = normalize_executor_resource_snapshot(metadata.get("resource_snapshot"))
        if (
            previous_snapshot is None
            or resource_snapshot.observed_at >= previous_snapshot.observed_at
        ):
            metadata["resource_snapshot"] = resource_snapshot.model_dump(
                mode="json",
                exclude={"freshness"},
            )
            metadata["resource_snapshot_received_at"] = received_at.isoformat()
    if isinstance(mcp_credential_revisions, dict):
        metadata[MCP_REVISIONS_KEY] = normalize_mcp_revisions(mcp_credential_revisions)
    if observed_capabilities is not None:
        capability_report = normalize_runtime_capability_report(observed_capabilities)
        if capability_report is None:
            metadata.pop("observed_capabilities", None)
            metadata["observed_capabilities_state"] = "unknown"
        else:
            metadata["observed_capabilities"] = capability_report.model_dump(mode="json")
            metadata.pop("observed_capabilities_state", None)
    return metadata


async def _send_error(ws: WebSocket, msg_id: Any, code: int, message: str) -> None:
    with contextlib.suppress(Exception):
        await ws.send_json(
            {
                "jsonrpc": "2.0",
                "error": {"code": code, "message": message},
                "id": msg_id,
            }
        )
