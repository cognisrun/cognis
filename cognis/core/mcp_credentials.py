"""Owner- and agent-scoped bearer bindings for executor MCP connections."""

from __future__ import annotations

import hashlib
import re
from typing import Any, cast

from cognis import json_codec as json
from cognis.core.mcp_values import (
    MCPRevision,
    MCPValueIssue,
    applied_revision,
    mcp_value_references,
    revision_fingerprint,
    revision_has_token,
    value_failure_status,
)
from cognis.core.value_references import ValueReferenceError, credential_reference_error
from cognis.models.agent import AgentDefinition
from cognis.models.credential import (
    CredentialAccessError,
    CredentialBinding,
    CredentialResolution,
    SourceConfirmation,
)
from cognis.models.tool import (
    MCP_SERVER_IDS_KEY,
    MCPAuthConfig,
    MCPServerConfig,
    effective_mcp_auth_config,
)
from cognis.ownership import is_shared_owner_email
from cognis.providers.credentials.external import BUILTIN_SOURCE
from cognis.store.queries import get_agent, get_executor_row, get_mcp_server


def executor_supports_mcp_credentials(capabilities: Any) -> bool:
    """Require explicit current-connection support, never persisted version guesses."""
    if isinstance(capabilities, dict):
        return capabilities.get("mcp_credential_bindings") is True
    return getattr(capabilities, "mcp_credential_bindings", False) is True


BEARER_VALUE_FIELD = "auth_config.credential_ref"


async def _binding_agent(
    *,
    session_factory: Any,
    credentials: Any,
    owner_email: str,
    auth: MCPAuthConfig,
    caller_agent_id: str | None,
) -> AgentDefinition:
    """The bound agent with its current durable grants, never caller-supplied permissions."""
    if (
        credentials is None
        or is_shared_owner_email(owner_email)
        or not auth.credential_agent_id
        or (caller_agent_id is not None and caller_agent_id != auth.credential_agent_id)
    ):
        raise CredentialAccessError(
            "mcp_credential_denied", "MCP credential binding is not authorized."
        )
    async with session_factory() as session:
        row = await get_agent(session, auth.credential_agent_id)
    if row is None or row.owner_email != owner_email or row.status != "active":
        raise CredentialAccessError(
            "mcp_credential_denied", "MCP credential binding is not authorized."
        )
    # Use only the durable identity and grants needed by the canonical credential resolver.
    agent = AgentDefinition(
        agent_id=row.agent_id,
        owner_email=owner_email,
        name=row.name,
        permissions=row.permissions or {},
    )
    credential_id = str(auth.credential_ref or "").removeprefix("$credential:").split(".", 1)[0]
    if agent.permissions is None or credential_id not in agent.permissions.allowed_credentials:
        raise CredentialAccessError(
            "credential_not_allowed", "MCP credential is not granted to the agent."
        )
    return agent


async def authorize_mcp_binding(
    *,
    session_factory: Any,
    credentials: Any,
    owner_email: str,
    auth: MCPAuthConfig,
    caller_agent_id: str | None,
) -> CredentialBinding:
    """Check that ``caller_agent_id`` may use the binding now, without reading the token."""
    agent = await _binding_agent(
        session_factory=session_factory,
        credentials=credentials,
        owner_email=owner_email,
        auth=auth,
        caller_agent_id=caller_agent_id,
    )
    return cast(
        CredentialBinding,
        await credentials.authorize_ref(auth.credential_ref, agent=agent, user_email=owner_email),
    )


async def resolve_mcp_credential(
    *,
    session_factory: Any,
    credentials: Any,
    owner_email: str,
    auth: MCPAuthConfig,
    caller_agent_id: str | None = None,
    confirm: SourceConfirmation | None = None,
) -> CredentialResolution:
    """Resolve a binding under current durable grants.

    The read is not reported to a vault: the caller does it with ``credentials.record_use`` once
    the executor really got the token.
    """
    agent = await _binding_agent(
        session_factory=session_factory,
        credentials=credentials,
        owner_email=owner_email,
        auth=auth,
        caller_agent_id=caller_agent_id,
    )
    try:
        resolved = await credentials.resolve_ref(
            auth.credential_ref,
            agent=agent,
            user_email=owner_email,
            record_use=False,
            confirm=confirm,
        )
    except CredentialAccessError:
        raise
    except Exception as exc:
        # Provider errors may contain secret-bearing payloads. Fail closed without echoing them.
        raise CredentialAccessError(
            "mcp_credential_unavailable", "MCP credential could not be resolved."
        ) from exc
    if not isinstance(resolved.value, str) or not re.fullmatch(
        r"[A-Za-z0-9._~+/-]+=*", resolved.value
    ):
        raise CredentialAccessError(
            "mcp_credential_invalid_token", "MCP credential is not a valid bearer token."
        )
    if not resolved.instance_id:
        raise CredentialAccessError(
            "mcp_credential_unavailable", "MCP credential generation is unavailable."
        )
    return cast(CredentialResolution, resolved)


def binding_needs_fingerprint(server: Any, source: str) -> bool:
    """Whether the binding's revision alone cannot tell that a value of the server changed.

    A vault gives its items no version, and neither has a reference in another header.
    """

    return source != BUILTIN_SOURCE or bool(mcp_value_references(server))


def mcp_credential_revision(
    server: Any, credential: CredentialResolution | CredentialBinding
) -> MCPRevision:
    """Bind the cached client to the reference, destination, headers and credential generation."""
    identity = json.dumps(
        {
            "server_id": server.server_id,
            "url": server.url,
            "transport": server.transport,
            "headers": server.headers or {},
            "auth_config": server.auth_config,
            "credential_instance": credential.instance_id,
        },
        sort_keys=True,
    )
    digest = hashlib.sha256(identity.encode()).hexdigest()
    return {"token_id": f"credential:{digest}", "token_version": credential.version}


def _applied_binding_revision(
    executor: Any, server: Any, binding: CredentialBinding
) -> MCPRevision:
    """The token the executor runs with now, if it belongs to exactly this binding.

    A call does not read the vault: it would ask it on every call and could differ between
    replicas for a moment after a rotation. The watcher replaces the token when the item changes.
    """

    applied = applied_revision(executor.runtime_metadata, server.server_id)
    if (
        applied is None
        or revision_fingerprint(applied) is None
        or not revision_has_token(applied, mcp_credential_revision(server, binding))
    ):
        raise CredentialAccessError(
            "mcp_credential_reload_pending",
            "The MCP server is being connected with its current credential. Try again shortly.",
        )
    return {"token_id": str(applied["token_id"]), "token_version": binding.version}


async def authorize_mcp_dispatch(
    *, session_factory: Any, credentials: Any, executor_id: str, server_id: str, agent_id: str
) -> MCPRevision | None:
    """Revalidate private binding and assignment at dispatch; return no secret values."""
    async with session_factory() as session:
        executor = await get_executor_row(session, executor_id)
        server = await get_mcp_server(session, server_id, include_shared=True)
    if server is None:
        raise CredentialAccessError("mcp_server_unavailable", "MCP server is unavailable.")
    auth = effective_mcp_auth_config(server.auth_config, server.headers)
    if auth.type != "credential_bearer":
        return None
    if (
        executor is None
        or executor.executor_type != "websocket"
        or executor.owner_email != server.owner_email
        or server.status != "active"
        or server_id not in (executor.config or {}).get(MCP_SERVER_IDS_KEY, [])
    ):
        raise CredentialAccessError(
            "mcp_credential_denied", "MCP credential executor is not authorized."
        )
    MCPServerConfig(
        name=server.name,
        transport=server.transport,
        url=server.url,
        headers=server.headers or {},
        auth_config=auth,
    )
    binding = await authorize_mcp_binding(
        session_factory=session_factory,
        credentials=credentials,
        owner_email=server.owner_email,
        auth=auth,
        caller_agent_id=agent_id,
    )
    if binding_needs_fingerprint(server, binding.source):
        return _applied_binding_revision(executor, server, binding)
    resolved = await resolve_mcp_credential(
        session_factory=session_factory,
        credentials=credentials,
        owner_email=server.owner_email,
        auth=auth,
        caller_agent_id=agent_id,
    )
    return mcp_credential_revision(server, resolved)


def mcp_credential_issue(error: CredentialAccessError) -> MCPValueIssue:
    """Why a bearer binding has no usable token, in the owner's words."""

    messages = {
        "credential_not_allowed": "The agent this server is bound to may not use the credential.",
        "mcp_credential_denied": "The agent or the owner of this credential binding changed.",
        "mcp_credential_invalid_token": "The selected field is not a valid bearer token.",
        "mcp_credential_executor_upgrade_required": (
            "The executor must be updated before it can use this kind of sign-in."
        ),
        "mcp_credential_websocket_required": (
            "This kind of sign-in needs an executor that connects over WebSocket."
        ),
        "mcp_credential_invalid_config": "The credential binding of this server is not valid.",
        "mcp_credential_unavailable": "The credential cannot be read right now.",
    }
    message = messages.get(error.code)
    if message is not None:
        return MCPValueIssue(
            field=BEARER_VALUE_FIELD,
            code=error.code,
            message=message,
            transient=error.code == "mcp_credential_unavailable",
        )
    reason: ValueReferenceError = credential_reference_error(
        error, what="the credential of this server"
    )
    return MCPValueIssue.from_error(BEARER_VALUE_FIELD, reason)


def mcp_credential_failure_status(server: Any, error: CredentialAccessError) -> dict[str, Any]:
    """Return value-free runtime diagnostics for a rejected binding."""
    return value_failure_status(server, [mcp_credential_issue(error)])
