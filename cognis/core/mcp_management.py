"""Owner-scoped MCP management shared by controller tools."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from types import SimpleNamespace
from typing import Any

from sqlalchemy import delete, select, update

from cognis.core.controller_mcp import HOST_EXECUTOR, host_refusal
from cognis.core.executor_policy import executor_is_inference_only, inference_only_refusal
from cognis.core.mcp_credentials import resolve_mcp_credential
from cognis.core.mcp_oauth import MCPOAuthError
from cognis.core.mcp_reference_access import (
    JudgedServers,
    MCPReferenceError,
    check_server_references,
    require_agent_assignment_access,
    require_agent_reference_access,
    require_judged_servers,
)
from cognis.core.mcp_values import (
    preserve_masked_auth,
    preserve_masked_values,
    visible_auth_config,
    visible_config_values,
)
from cognis.core.packages.ownership import OwnedByAppError, structure_owner
from cognis.models.credential import CredentialAccessError
from cognis.models.tool import MCP_SERVER_IDS_KEY, MCPServerConfig, effective_mcp_auth_config
from cognis.ownership import is_shared_owner_email
from cognis.store.models import ExecutorRow, MCPServerRow, executor_observed_tools_deferred
from cognis.store.queries import (
    create_mcp_server,
    get_executor_row,
    get_mcp_server,
    list_executors,
    list_mcp_servers,
    mcp_server_referenced_by_executors,
)


class MCPManagementError(ValueError):
    """Expected user-facing MCP management failure."""

    def __init__(self, message: str, *, code: str = "mcp_management_error") -> None:
        super().__init__(message)
        self.code = code


# What an installed app's setup decides about its servers: where they are, how they sign
# in (shared sign-in group, origins, scopes, client) and who calls them. Only the app's
# plan and apply change these; names, descriptions and timeouts stay editable.
_APP_FIXED_FIELDS = ("url", "auth_config", "host")


async def app_server_refusal(
    session: Any, existing: Any, updates: dict[str, Any]
) -> OwnedByAppError | None:
    """The refusal of ``updates`` when they change where or how an installed app's
    server connects (``packages.ownership``); None when the update is allowed."""
    changed = False
    for field in _APP_FIXED_FIELDS:
        if field not in updates:
            continue
        if field == "auth_config":
            headers = updates.get("headers", existing.headers)
            after = effective_mcp_auth_config(updates[field], headers).model_dump(mode="json")
            before = effective_mcp_auth_config(existing.auth_config, existing.headers)
            changed |= after != before.model_dump(mode="json")
        else:
            changed |= updates[field] != getattr(existing, field)
    if not changed:
        return None
    owner = await structure_owner(session, ("mcp_server",), existing.server_id)
    return OwnedByAppError(owner) if owner is not None else None


ReconfigureCallback = Callable[[str, str], Awaitable[None]]
OAuthStatusCallback = Callable[[str, str], Awaitable[dict[str, Any] | None]]
OAuthDisconnectCallback = Callable[[str, str], Awaitable[dict[str, Any]]]


@dataclass(slots=True)
class MCPManagementDependencies:
    session_factory: Any
    credentials: Any | None = None
    caller_agent_id: str | None = None
    oauth_service: Any | None = None
    reconfigure_server: ReconfigureCallback | None = None
    reconfigure_executor: ReconfigureCallback | None = None
    oauth_status: OAuthStatusCallback | None = None
    oauth_disconnect: OAuthDisconnectCallback | None = None


def _server_payload(row: Any) -> dict[str, Any]:
    auth = effective_mcp_auth_config(row.auth_config, row.headers)
    auth_payload = {
        key: value for key, value in visible_auth_config(auth).items() if value is not None
    }
    return {
        "server_id": row.server_id,
        "name": row.name,
        "description": row.description,
        "transport": row.transport,
        "command": row.command,
        "url": row.url,
        "args": list(row.args or []),
        "env": visible_config_values(row.env),
        "headers": visible_config_values(row.headers),
        "auth_config": auth_payload,
        "timeout_seconds": row.timeout_seconds,
        "status": row.status,
        "host": row.host,
        "updated_at": row.updated_at.isoformat(),
    }


async def _owned_server(deps: MCPManagementDependencies, owner: str, server_id: str) -> Any:
    async with deps.session_factory() as session:
        row = await get_mcp_server(session, server_id, owner_email=owner, include_shared=False)
    if row is None:
        raise MCPManagementError("MCP server not found")
    return row


async def _visible_server(deps: MCPManagementDependencies, owner: str, server_id: str) -> Any:
    async with deps.session_factory() as session:
        row = await get_mcp_server(session, server_id, owner_email=owner, include_shared=True)
    if row is None:
        raise MCPManagementError("MCP server not found")
    return row


async def _owned_websocket_executor(
    deps: MCPManagementDependencies, owner: str, executor_id: str
) -> Any:
    async with deps.session_factory() as session:
        row = await get_executor_row(
            session,
            executor_id,
            owner_email=owner,
            include_shared=False,
            defer_observed_tools=True,
        )
    if row is None or row.executor_type != "websocket" or is_shared_owner_email(row.owner_email):
        raise MCPManagementError("Owned WebSocket executor not found")
    return row


async def handle_mcp_management_action(
    *,
    deps: MCPManagementDependencies,
    actor_email: str,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    action = str(arguments.get("action") or "")
    if action == "servers_list":
        async with deps.session_factory() as session:
            server_rows = await list_mcp_servers(
                session, owner_email=actor_email, include_shared=False
            )
        return {"servers": [_server_payload(row) for row in server_rows]}
    if action == "servers_get":
        return {
            "server": _server_payload(
                await _owned_server(deps, actor_email, str(arguments["server_id"]))
            )
        }
    if action == "executors_list":
        async with deps.session_factory() as session:
            executor_rows = await list_executors(
                session,
                owner_email=actor_email,
                include_shared=False,
                defer_observed_tools=True,
            )
        return {
            "executors": [
                {
                    "executor_id": row.executor_id,
                    "name": row.name,
                    "runtime_state": row.runtime_state,
                    "desired_config_version": row.desired_config_version,
                    "applied_config_version": row.applied_config_version,
                }
                for row in executor_rows
                if row.executor_type == "websocket"
            ]
        }
    if action == "servers_create":
        candidate = {
            key: arguments.get(key)
            for key in (
                "server_id",
                "name",
                "transport",
                "command",
                "url",
                "args",
                "env",
                "headers",
                "auth_config",
                "timeout_seconds",
            )
            if key in arguments
        }
        try:
            config = MCPServerConfig.model_validate(candidate)
        except ValueError as exc:
            raise MCPManagementError(str(exc)) from exc
        await _authorize_write(deps, actor_email, config)
        host = str(arguments.get("host") or HOST_EXECUTOR)
        async with deps.session_factory() as session:
            refusal = await host_refusal(
                session,
                SimpleNamespace(
                    transport=config.transport,
                    auth_config=config.auth_config,
                    headers=config.headers,
                    owner_email=actor_email,
                    server_id=None,
                ),
                host,
            )
            if refusal is not None:
                raise MCPManagementError(refusal[1])
            row = await create_mcp_server(
                session,
                host=host,
                server_id=config.server_id,
                name=config.name,
                transport=config.transport,
                command=config.command,
                url=config.url,
                args=config.args,
                env=config.env,
                headers=config.headers,
                auth_config=effective_mcp_auth_config(
                    config.auth_config,
                    config.headers,
                ).model_dump(mode="json"),
                timeout_seconds=config.timeout_seconds,
                description=arguments.get("description"),
                owner_email=actor_email,
            )
            await session.commit()
        return {"status": "created", "server": _server_payload(row)}
    if action == "servers_update":
        server_id = str(arguments["server_id"])
        existing = await _owned_server(deps, actor_email, server_id)
        expected = arguments.get("expected_updated_at")
        if expected and existing.updated_at.isoformat() != expected:
            raise MCPManagementError("MCP server changed; inspect it and retry")
        updates = {
            key: arguments[key]
            for key in (
                "name",
                "transport",
                "command",
                "url",
                "args",
                "env",
                "headers",
                "auth_config",
                "timeout_seconds",
                "description",
                "host",
            )
            if key in arguments
        }
        for field in ("env", "headers"):
            if isinstance(updates.get(field), dict):
                updates[field] = preserve_masked_values(updates[field], getattr(existing, field))
        stored_auth = effective_mcp_auth_config(existing.auth_config, existing.headers)
        if isinstance(updates.get("auth_config"), dict):
            updates["auth_config"] = preserve_masked_auth(updates["auth_config"], stored_auth)
        async with deps.session_factory() as session:
            owned = await app_server_refusal(session, existing, updates)
        if owned is not None:
            raise MCPManagementError(str(owned), code=owned.code)
        merged = {
            key: updates.get(key, getattr(existing, key))
            for key in (
                "name",
                "transport",
                "command",
                "url",
                "args",
                "env",
                "headers",
                "auth_config",
                "timeout_seconds",
            )
        }
        try:
            config = MCPServerConfig.model_validate(merged)
        except ValueError as exc:
            raise MCPManagementError(str(exc)) from exc
        # The row judged here is the row written: the update below matches its revision.
        if _runtime_config(config) != _runtime_config(existing):
            await _authorize_write(deps, actor_email, config, previous=existing)
        revision = _parse_revision(str(expected))
        async with deps.session_factory() as session:
            refusal = await host_refusal(
                session,
                SimpleNamespace(
                    transport=config.transport,
                    auth_config=merged["auth_config"],
                    headers=merged["headers"],
                    owner_email=actor_email,
                    server_id=server_id,
                ),
                str(updates.get("host", existing.host)),
            )
            if refusal is not None:
                raise MCPManagementError(refusal[1])
            result = await session.execute(
                update(MCPServerRow)
                .where(
                    MCPServerRow.server_id == server_id,
                    MCPServerRow.owner_email == actor_email,
                    MCPServerRow.updated_at == revision,
                )
                .values(**updates)
            )
            if result.rowcount != 1:
                raise MCPManagementError("MCP server changed; inspect it and retry")
            await session.commit()
            updated_row = await get_mcp_server(
                session, server_id, owner_email=actor_email, include_shared=False
            )
        if updated_row is None:
            raise MCPManagementError("MCP server not found after update")
        if deps.reconfigure_server is not None:
            await deps.reconfigure_server(server_id, "mcp_management_update")
        return {"status": "updated", "server": _server_payload(updated_row)}
    if action == "servers_delete":
        server_id = str(arguments["server_id"])
        await _owned_server(deps, actor_email, server_id)
        revision = _parse_revision(str(arguments["expected_updated_at"]))
        async with deps.session_factory() as session:
            locked_server = (
                await session.execute(
                    select(MCPServerRow)
                    .where(
                        MCPServerRow.server_id == server_id,
                        MCPServerRow.owner_email == actor_email,
                    )
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if locked_server is None:
                raise MCPManagementError("MCP server not found")
            await session.execute(
                select(ExecutorRow)
                .where(ExecutorRow.owner_email == actor_email)
                .options(executor_observed_tools_deferred())
                .with_for_update()
            )
            references = await mcp_server_referenced_by_executors(
                session, server_id, owner_email=actor_email, include_shared=False
            )
            if references:
                raise MCPManagementError(
                    f"MCP server is assigned to executor(s): {', '.join(references)}"
                )
            # Its sign-in state references the server: it goes in the same commit.
            releases = (
                await deps.oauth_service.forget_server(
                    session, owner_email=actor_email, server_id=server_id
                )
                if deps.oauth_service is not None
                else []
            )
            result = await session.execute(
                delete(MCPServerRow).where(
                    MCPServerRow.server_id == server_id,
                    MCPServerRow.owner_email == actor_email,
                    MCPServerRow.updated_at == revision,
                )
            )
            if result.rowcount != 1:
                raise MCPManagementError("MCP server changed; inspect it and retry")
            await session.commit()
        if releases and deps.oauth_service is not None:
            await deps.oauth_service.release_forgotten(releases)
        return {"status": "deleted", "server_id": server_id}
    if action.startswith("assignments_"):
        executor_id = str(arguments["executor_id"])
        executor = await _owned_websocket_executor(deps, actor_email, executor_id)
        if action == "assignments_get":
            return {
                "executor_id": executor_id,
                "server_ids": list((executor.config or {}).get(MCP_SERVER_IDS_KEY, [])),
                "desired_config_version": executor.desired_config_version,
                "applied_config_version": executor.applied_config_version,
            }
        expected = int(arguments["expected_config_version"])
        requested = list(dict.fromkeys(str(item) for item in arguments["server_ids"]))
        judged: JudgedServers = {}
        if action != "assignments_remove":
            assigned = (executor.config or {}).get(MCP_SERVER_IDS_KEY, [])
            judged = await _require_reference_access(
                require_agent_assignment_access(
                    session_factory=deps.session_factory,
                    credentials=deps.credentials,
                    owner_email=actor_email,
                    agent_id=deps.caller_agent_id or "",
                    server_ids=[item for item in requested if item not in assigned],
                )
            )
        async with deps.session_factory() as session:
            requested_rows = (
                (
                    await session.execute(
                        select(MCPServerRow)
                        .where(
                            MCPServerRow.server_id.in_(sorted(set(requested))),
                            MCPServerRow.owner_email == actor_email,
                        )
                        .order_by(MCPServerRow.server_id)
                        .with_for_update()
                    )
                )
                .scalars()
                .all()
            )
            if {item.server_id for item in requested_rows} != set(requested):
                raise MCPManagementError("MCP server not found")
            await _require_reference_access(require_judged_servers(session, judged))
            row = (
                await session.execute(
                    select(ExecutorRow)
                    .where(
                        ExecutorRow.executor_id == executor_id,
                        ExecutorRow.owner_email == actor_email,
                    )
                    .options(executor_observed_tools_deferred())
                    .with_for_update()
                )
            ).scalar_one_or_none()
            if row is None or int(row.desired_config_version or 0) != expected:
                raise MCPManagementError("Executor configuration changed; inspect it and retry")
            if action != "assignments_remove" and requested and executor_is_inference_only(row):
                raise MCPManagementError(inference_only_refusal(executor_id))
            current = list((row.config or {}).get(MCP_SERVER_IDS_KEY, []))
            if action == "assignments_set":
                updated = requested
            elif action == "assignments_add":
                updated = list(dict.fromkeys([*current, *requested]))
            elif action == "assignments_remove":
                removed = set(requested)
                updated = [item for item in current if item not in removed]
            else:
                raise MCPManagementError(f"Unknown action: {action}")
            changed = updated != current
            if changed:
                executor_config: dict[str, Any] = dict(row.config or {})
                executor_config[MCP_SERVER_IDS_KEY] = updated
                desired = expected + 1
                result = await session.execute(
                    update(ExecutorRow)
                    .where(
                        ExecutorRow.executor_id == executor_id,
                        ExecutorRow.owner_email == actor_email,
                        ExecutorRow.desired_config_version == expected,
                    )
                    .values(config=executor_config, desired_config_version=desired)
                )
                if result.rowcount != 1:
                    raise MCPManagementError("Executor configuration changed; inspect it and retry")
                await session.commit()
            else:
                desired = expected
        if changed and deps.reconfigure_executor is not None:
            await deps.reconfigure_executor(executor_id, "mcp_management_assignment")
        return {
            "status": "updated" if changed else "unchanged",
            "executor_id": executor_id,
            "server_ids": updated,
            "desired_config_version": desired,
        }
    if action == "oauth_authorize":
        server_id = str(arguments["server_id"])
        await _visible_server(deps, actor_email, server_id)
        if deps.oauth_service is None:
            raise MCPManagementError("MCP OAuth service is unavailable")
        try:
            started = await deps.oauth_service.start_authorization(
                user_email=actor_email, server_id=server_id
            )
        except MCPOAuthError as exc:
            raise MCPManagementError(str(exc)) from exc
        return {
            "status": "authorization_pending",
            "authorization_url": started.authorization_url,
            "transaction_id": started.transaction_id,
            "issuer": started.issuer,
            "authorization_server": started.authorization_server,
            "scopes": started.scopes,
            "resource": started.resource,
            "flow": started.flow,
            "verification_uri": started.verification_uri,
            "verification_uri_complete": started.verification_uri_complete,
            "user_code": started.user_code,
            "interval": started.interval,
            "callback_mode": started.callback_mode,
            "oauth_executor_id": started.oauth_executor_id,
            "oauth_executor_name": started.oauth_executor_name,
            "redirect_uri": started.redirect_uri,
            "instructions": started.instructions,
            "expires_at": started.expires_at.isoformat(),
        }
    if action in {"oauth_status", "oauth_disconnect"}:
        server_id = str(arguments["server_id"])
        await _visible_server(deps, actor_email, server_id)
        if action == "oauth_disconnect":
            if deps.oauth_disconnect is None:
                raise MCPManagementError("MCP OAuth disconnect is unavailable")
            return await deps.oauth_disconnect(actor_email, server_id)
        if deps.oauth_status is None:
            raise MCPManagementError("MCP OAuth status is unavailable")
        payload = await deps.oauth_status(actor_email, server_id)
        if payload is None:
            raise MCPManagementError("MCP server not found")
        return payload
    raise MCPManagementError(f"Unknown action: {action}")


def _runtime_config(server: Any) -> dict[str, Any]:
    """Everything of a server except what no value depends on: name, description, timeout."""

    return {
        "transport": server.transport,
        "command": server.command,
        "url": server.url,
        "args": list(server.args or []),
        "env": dict(server.env or {}),
        "headers": dict(server.headers or {}),
        "auth_config": effective_mcp_auth_config(server.auth_config, server.headers),
    }


async def _authorize_write(
    deps: MCPManagementDependencies,
    actor: str,
    config: MCPServerConfig,
    *,
    previous: Any | None = None,
) -> None:
    """Refuse a server whose stored values the calling agent may not use."""

    try:
        check_server_references(config, shared=False)
    except MCPReferenceError as exc:
        raise MCPManagementError(exc.message, code=exc.code) from None
    await _validate_binding(deps, actor, config)
    await _require_reference_access(
        require_agent_reference_access(
            session_factory=deps.session_factory,
            credentials=deps.credentials,
            owner_email=actor,
            agent_id=deps.caller_agent_id or "",
            server=config,
            previous=previous,
        )
    )


async def _require_reference_access[T](check: Awaitable[T]) -> T:
    try:
        return await check
    except MCPReferenceError as exc:
        raise MCPManagementError(exc.message, code=exc.code) from None


async def _validate_binding(
    deps: MCPManagementDependencies, actor: str, config: MCPServerConfig
) -> None:
    auth = effective_mcp_auth_config(config.auth_config, config.headers)
    if auth.type != "credential_bearer":
        return
    if not deps.caller_agent_id:
        raise MCPManagementError("Credential binding requires an authorized agent context.")
    try:
        # Configuration authority does not change the binding's runtime consumer.
        # Both principals need their own current, same-owner credential grant.
        await resolve_mcp_credential(
            session_factory=deps.session_factory,
            credentials=deps.credentials,
            owner_email=actor,
            auth=auth.model_copy(update={"credential_agent_id": deps.caller_agent_id}),
            caller_agent_id=deps.caller_agent_id,
        )
        if auth.credential_agent_id != deps.caller_agent_id:
            await resolve_mcp_credential(
                session_factory=deps.session_factory,
                credentials=deps.credentials,
                owner_email=actor,
                auth=auth,
            )
    except CredentialAccessError as exc:
        raise MCPManagementError(f"MCP credential binding rejected ({exc.code}).") from exc


def _parse_revision(value: str) -> datetime:
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise MCPManagementError("expected_updated_at must be an ISO-8601 timestamp") from exc
