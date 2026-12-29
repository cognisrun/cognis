"""Which stored values an MCP server may name, and which agent may change such a server.

``check_server_references`` holds the rules for everybody who writes a server. An agent that
writes one also needs access to every value the server names, by its own grants
(``require_agent_reference_access``). Nothing is checked per destination, and what an account may
do inside a vault is decided by the vault.
"""

from __future__ import annotations

import contextlib
from collections.abc import Iterable
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from cognis.core.mcp_credentials import BEARER_VALUE_FIELD
from cognis.core.mcp_values import SHARED_SERVER_MESSAGE, mcp_value_references
from cognis.core.value_references import (
    ValueReferenceError,
    credential_reference_error,
    parse_reference,
)
from cognis.models.agent import AgentDefinition
from cognis.models.credential import CredentialAccessError
from cognis.models.tool import effective_mcp_auth_config
from cognis.store.models import MCPServerRow
from cognis.store.queries import get_agent, get_mcp_server
from cognis.value_refs import CREDENTIAL_REF_PREFIX, ValueReference

# When each server that an agent wants to assign was last changed.
JudgedServers = dict[str, datetime]

CLIENT_SECRET_FIELD = "auth_config.client_secret_ref"


class MCPReferenceError(ValueError):
    """A server may not hold a reference, or this agent may not write it. Holds no value."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def _no_access(reference: ValueReference) -> str:
    return (
        f"this agent has no access to {reference.label}. Grant it to the agent, or ask the owner "
        "to make this change in Settings."
    )


def configured_values(server: Any) -> list[tuple[str, str]]:
    """``(field, raw value)`` of everything in ``server`` that names a stored value."""

    raw = mcp_value_references(server)
    auth = effective_mcp_auth_config(server.auth_config, server.headers)
    if auth.credential_ref:
        raw.append((BEARER_VALUE_FIELD, auth.credential_ref))
    if auth.client_secret_ref:
        raw.append((CLIENT_SECRET_FIELD, auth.client_secret_ref))
    return raw


def check_server_references(server: Any, *, shared: bool) -> None:
    """Refuse a malformed or misplaced reference, and a personal credential in a shared server."""

    for field, text in (
        ("command", server.command),
        ("url", server.url),
        *(("args", item) for item in server.args or []),
    ):
        if CREDENTIAL_REF_PREFIX in (text or ""):
            raise MCPReferenceError(
                "mcp_reference_invalid",
                f"{field}: a stored value can be used only in env, headers and sign-in settings.",
            )
    for field, value in configured_values(server):
        problem = "The OAuth client secret must be a stored value, not the secret itself."
        try:
            reference = parse_reference(value)
        except ValueReferenceError as exc:
            reference, problem = None, exc.message
        # Only the client secret can be a literal here; the other values are always references.
        if reference is None or (field == CLIENT_SECRET_FIELD and reference.prefix):
            raise MCPReferenceError("mcp_reference_invalid", f"{field}: {problem}")
        if shared and reference.kind == "credential":
            raise MCPReferenceError(
                "mcp_reference_shared_server", f"{field}: {SHARED_SERVER_MESSAGE}"
            )


async def require_agent_reference_access(
    *,
    session_factory: Any,
    credentials: Any,
    owner_email: str,
    agent_id: str,
    server: Any,
    previous: Any | None = None,
) -> None:
    """Refuse unless ``agent_id`` may use every value ``server`` names.

    Something that is no usable reference delivers no value, so it needs no access.
    ``previous`` is the stored server before the change. An agent cannot introduce a ``$secret:``
    reference: that form is kept only for what the owner already configured with it.
    """

    references = []
    for field, value in configured_values(server):
        with contextlib.suppress(ValueReferenceError):
            reference = parse_reference(value)
            if reference is not None:
                references.append((field, reference))
    if not references:
        return
    known = {value for _, value in configured_values(previous)} if previous is not None else set()
    async with session_factory() as session:
        row = await get_agent(session, agent_id)
    if row is None or row.owner_email != owner_email or row.status != "active":
        raise MCPReferenceError(
            "mcp_reference_not_granted", "This agent may not use the stored values of the server."
        )
    # The durable grants, never permissions the caller supplied.
    agent = AgentDefinition(
        agent_id=row.agent_id,
        owner_email=owner_email,
        name=row.name,
        permissions=row.permissions or {},
    )
    for field, reference in references:
        if reference.kind == "secret":
            if reference.label not in known:
                raise MCPReferenceError(
                    "mcp_secret_reference_protected",
                    f"{field}: an agent cannot add {reference.label}. Use a credential it is "
                    f"granted, as {CREDENTIAL_REF_PREFIX}<id>.<field>.",
                )
            allowed = agent.permissions.allowed_secrets if agent.permissions else []
            refusal = None if reference.name in allowed else _no_access(reference)
        else:
            refusal = await _credential_refusal(credentials, reference, agent, owner_email)
        if refusal is not None:
            raise MCPReferenceError(
                "mcp_reference_not_granted",
                f"{field}: {refusal} The name, description and "
                "timeout can be changed without access to it.",
            )


async def require_agent_assignment_access(
    *,
    session_factory: Any,
    credentials: Any,
    owner_email: str,
    agent_id: str,
    server_ids: Iterable[str],
) -> JudgedServers:
    """The same rule for servers an agent newly assigns to an executor, which starts them.

    Returns what was judged, for ``require_judged_servers`` in the transaction of the write.
    """

    judged: JudgedServers = {}
    for server_id in server_ids:
        async with session_factory() as session:
            server = await get_mcp_server(
                session, server_id, owner_email=owner_email, include_shared=True
            )
        if server is None:
            # One that appears before the write would not have been judged.
            raise MCPReferenceError("mcp_server_not_found", "MCP server not found")
        await require_agent_reference_access(
            session_factory=session_factory,
            credentials=credentials,
            owner_email=owner_email,
            agent_id=agent_id,
            server=server,
            previous=server,
        )
        judged[server_id] = server.updated_at
    return judged


async def require_judged_servers(session: AsyncSession, judged: JudgedServers) -> None:
    """Refuse the assignment when a server changed since its values were judged.

    The servers stay locked until the caller's transaction ends. Every writer locks servers before
    the executor, so call this before the executor's row is locked.
    """

    if not judged:
        return
    rows = await session.execute(
        select(MCPServerRow.server_id, MCPServerRow.updated_at)
        .where(MCPServerRow.server_id.in_(judged))
        .order_by(MCPServerRow.server_id)
        .with_for_update()
    )
    if dict(rows.tuples().all()) != judged:
        raise MCPReferenceError(
            "mcp_server_changed", "An MCP server changed meanwhile. Inspect it and try again."
        )


async def _credential_refusal(
    credentials: Any, reference: ValueReference, agent: AgentDefinition, owner_email: str
) -> str | None:
    try:
        await credentials.authorize_ref(reference.label, agent=agent, user_email=owner_email)
    except CredentialAccessError as exc:
        if exc.code == "credential_not_allowed":
            return _no_access(reference)
        return credential_reference_error(exc, what=reference.description).message
    return None
