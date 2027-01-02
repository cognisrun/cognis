"""MCP servers the controller lists and calls itself, for their owner.

A private remote HTTP MCP server with ``host == "controller"`` does not need an
executor: the controller lists its tools with the owner's values (stored header values,
the owner's OAuth token) and the tool router calls them the same way. So a person who
has only the instance's shared executor can still use their own remote services.

Owned here:

- which servers qualify (:func:`host_problem`): streamable HTTP or SSE, auth ``none``,
  ``static_headers`` or ``oauth2``, a personal owner. stdio servers and
  ``credential_bearer`` bindings stay executor-only.
- every connection goes through a destination-checking transport
  (:func:`destination_transport`): https only, no private, loopback or link-local
  address unless the operator trusts it (``COGNIS_MCP_OAUTH_TRUSTED_DESTINATIONS``),
  checked again for every request and redirect.
- the tool catalog (``mcp_controller_catalogs``): content-free tool metadata, listed
  again when it is older than the server's last change or the owner's last token
  change, or after a failed listing once :data:`RETRY_FAILED_AFTER` has passed, or on
  an explicit refresh.
- the turn inventory (:func:`inventory_tools`): the owner's own turns only (the acting
  user is the agent's owner); runtime and preview both call it.

No DB session is held across network I/O. A listing that fails stores a fixed error
code and leaves the server's tools out until it lists again.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import sqlalchemy as sa

from cognis.core.mcp_oauth import MCPOAuthError, sign_in_group
from cognis.core.mcp_oauth_network import resolve_controller_mcp_destination
from cognis.core.mcp_values import mcp_value_references
from cognis.core.pinned_transport import DestinationRefusedError, PinnedDestinationTransport
from cognis.mcp_runtime import (
    HTTP_MCP_TRANSPORTS,
    MCPClientError,
    build_mcp_client,
    mcp_tools_to_definitions,
)
from cognis.models.tool import (
    MCPAuthConfig,
    MCPServerConfig,
    ToolDefinition,
    effective_mcp_auth_config,
)
from cognis.ownership import is_shared_owner_email
from cognis.store.models import MCPControllerCatalogRow, MCPOAuthTokenRow, MCPServerRow

logger = logging.getLogger(__name__)

HOST_CONTROLLER = "controller"
HOST_EXECUTOR = "executor"
CONTROLLER_AUTH_TYPES = frozenset({"none", "static_headers", "oauth2"})
# A failed listing is tried again on a later turn, not on every one.
RETRY_FAILED_AFTER = timedelta(minutes=5)
# One listing; the turn waits for it only while the catalog is missing or stale.
LIST_TIMEOUT_SECONDS = 20.0
CONNECT_TIMEOUT_SECONDS = 10


def host_problem(row: Any) -> str | None:
    """Why this server cannot be hosted by the controller, as a fixed code; None if it can."""
    if row.transport not in HTTP_MCP_TRANSPORTS:
        return "controller_host_transport"
    auth = effective_mcp_auth_config(row.auth_config, row.headers or {})
    if auth.type not in CONTROLLER_AUTH_TYPES:
        return "controller_host_auth"
    if is_shared_owner_email(row.owner_email):
        return "controller_host_shared"
    return None


class RedirectRefusedError(httpx.HTTPError):
    """A controller-hosted server answered with a redirect, which is never followed."""


class _CheckedTransport(PinnedDestinationTransport):
    """Notes every refusal: the MCP client reports it only as a timeout."""

    def __init__(self, refused: list[str]) -> None:
        super().__init__(
            lambda url: (resolve_controller_mcp_destination(str(url)),),
            endpoint_name="MCP server",
        )
        self._refused = refused

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        try:
            response = await super().handle_async_request(request)
        except DestinationRefusedError:
            self._refused.append("destination_refused")
            raise
        if 300 <= response.status_code < 400:
            # Refused here, below every client: nothing sends the request (and its
            # credential) on to the Location, whatever the client's redirect setting.
            await response.aclose()
            self._refused.append("redirect_refused")
            raise RedirectRefusedError("MCP server answered with a redirect")
        return response


def destination_transport(refused: list[str]) -> httpx.AsyncBaseTransport:
    """A transport that checks and pins the destination of every request.

    https, public addresses only unless the operator trusts the exact host
    (``resolve_controller_mcp_destination``), and no redirects. Each refusal appends its
    code (``destination_refused``, ``redirect_refused``) to ``refused``.
    """
    return _CheckedTransport(refused)


def checked_client_options(refused: list[str]) -> dict[str, Any]:
    """``build_mcp_client`` options for a controller-hosted server."""
    return {"http_transport": lambda: destination_transport(refused)}


def is_controller_hosted(row: Any) -> bool:
    """Whether the controller lists and calls this server."""
    return getattr(row, "host", HOST_EXECUTOR) == HOST_CONTROLLER


_HOST_MESSAGES = {
    "controller_host_transport": "Only streamable HTTP and SSE servers can run on the controller.",
    "controller_host_auth": (
        "A server on the controller uses no sign-in, stored header values or OAuth; "
        "credential bindings need an executor."
    ),
    "controller_host_shared": "Shared servers run on executors.",
    "controller_host_assigned": (
        "Remove the server from its executors first; on the controller it reaches every "
        "executor by itself."
    ),
}


async def host_refusal(db: Any, row: Any, host: str) -> tuple[str, str] | None:
    """Why ``row`` (a server or its candidate config with ``owner_email``) cannot get ``host``.

    Returns ``(code, message)``, or None when it can.
    """
    if host != HOST_CONTROLLER:
        return None
    code = host_problem(row)
    if code is None and getattr(row, "server_id", None):
        from cognis.models.tool import MCP_SERVER_IDS_KEY
        from cognis.store.models import ExecutorRow

        configs = await db.scalars(
            sa.select(ExecutorRow.config).where(ExecutorRow.owner_email == row.owner_email)
        )
        if any(
            row.server_id in ((config or {}).get(MCP_SERVER_IDS_KEY) or []) for config in configs
        ):
            code = "controller_host_assigned"
    return None if code is None else (code, _HOST_MESSAGES[code])


async def serves_only(
    db: Any, *, user_email: str, conversation_id: str | None, task_id: str | None
) -> bool:
    """Whether the work serves ``user_email`` alone (no federated, contact or other outside
    audience, also none inherited from the task, schedule, hook or controller chat that
    started it). The one audience derivation: ``executor_rules.work_audience``.
    """
    from cognis.core.executor_rules import work_audience

    return not await work_audience(
        db, user_email=user_email, conversation_id=conversation_id, task_id=task_id
    )


def controller_dispatch_refusal(
    row: Any, *, user_email: str, owner_audience: bool, service_ready: bool
) -> str | None:
    """Why the controller may not call this controller-hosted server now, as a code.

    Only turns that serve its owner alone call it (``serves_only``), and only while it
    qualifies for the host.
    """
    if row.owner_email != user_email:
        return "controller_host_not_owner"
    if not owner_audience:
        return "controller_host_not_owner_audience"
    if host_problem(row) is not None:
        return "controller_host_invalid"
    if not service_ready:
        return "controller_host_unavailable"
    return None


@dataclass(frozen=True)
class Catalog:
    """What a server listed: its tools, or the code of the failure."""

    tools: list[dict[str, Any]]
    error_code: str | None
    listed_at: datetime


def _aware(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def is_stale(
    catalog: MCPControllerCatalogRow | None,
    server: MCPServerRow,
    token_changed_at: datetime | None,
    now: datetime,
) -> bool:
    """Whether the catalog must be listed again before it is used."""
    if catalog is None:
        return True
    listed = _aware(catalog.listed_at)
    assert listed is not None
    if catalog.error_code is not None and now - listed >= RETRY_FAILED_AFTER:
        return True
    changed = [_aware(server.updated_at), _aware(token_changed_at)]
    return any(item is not None and item > listed for item in changed)


async def list_catalog(
    session_factory: Any,
    oauth_service: Any,
    server: MCPServerRow,
    *,
    require_sign_in: bool = False,
) -> Catalog:
    """List the server's tools now with its owner's values and store the result.

    ``require_sign_in``: an OAuth server without a usable token fails with
    ``authorization_required`` instead of listing anonymously.
    """
    now = datetime.now(UTC)
    refused: list[str] = []
    try:
        tools = await asyncio.wait_for(
            _list_tools(oauth_service, server, refused, require_sign_in=require_sign_in),
            timeout=LIST_TIMEOUT_SECONDS,
        )
        catalog = Catalog(tools, None, now)
    except TimeoutError:
        catalog = Catalog([], refused[0] if refused else "server_unreachable", now)
    except _ListingFailed as exc:
        catalog = Catalog([], exc.code, now)
    if catalog.error_code is not None:
        logger.info(
            "controller_mcp: listing failed",
            extra={"extra_data": {"server_id": server.server_id, "error_code": catalog.error_code}},
        )
    async with session_factory() as db:
        row = await db.get(MCPControllerCatalogRow, server.server_id, with_for_update=True)
        if await db.get(MCPServerRow, server.server_id) is None:
            return catalog
        if row is None:
            db.add(
                MCPControllerCatalogRow(
                    server_id=server.server_id,
                    tools=catalog.tools,
                    listed_at=catalog.listed_at,
                    error_code=catalog.error_code,
                )
            )
        else:
            row.tools = catalog.tools
            row.listed_at = catalog.listed_at
            row.error_code = catalog.error_code
        await db.commit()
    return catalog


class _ListingFailed(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


async def server_headers(
    oauth_service: Any, server: MCPServerRow, *, user_email: str
) -> tuple[dict[str, str], dict[str, str], Any]:
    """The server's headers with the owner's stored values: (headers, secrets, values).

    Raises ``_ListingFailed`` with the issue's code when a value cannot be read.
    """
    headers = dict(server.headers or {})
    if not mcp_value_references(server):
        return headers, {}, None
    values = await oauth_service.resolve_header_values(server, user_email=user_email)
    if values.issues:
        raise _ListingFailed(values.issues[0].code)
    return dict(values.headers), dict(values.secrets), values


async def _owner_client(
    oauth_service: Any, server: MCPServerRow, refused: list[str]
) -> tuple[Any, Any, bool]:
    """A client with the owner's values: (client, header values, signed in).

    Destinations it refuses are appended to ``refused``.

    ``signed in`` is False for an OAuth server without a usable token; the client then
    connects anonymously: some services (Google's) list their tools without sign-in, the
    others answer 401, which reads as authorization_required.
    """
    if host_problem(server) is not None:
        raise _ListingFailed("controller_host_invalid")
    if oauth_service is None:
        raise _ListingFailed("controller_host_unavailable")
    headers, secrets, values = await server_headers(
        oauth_service, server, user_email=server.owner_email
    )
    signed_in = True
    auth = effective_mcp_auth_config(server.auth_config, server.headers or {})
    if auth.type == "oauth2":
        token = await oauth_service.inject_authorization_header(
            user_email=server.owner_email,
            server=server,
            headers={k: v for k, v in headers.items() if k.lower() != "authorization"},
            delivery_mode="silent",
            start_authorization_if_required=False,
        )
        headers = token.headers
        signed_in = not token.authorization_required
    config = MCPServerConfig(
        name=server.name,
        transport=server.transport,
        url=server.url,
        headers=headers,
        auth_config=MCPAuthConfig(type="static_headers"),
        timeout_seconds=max(int(server.timeout_seconds or 0), 1),
        connect_timeout_seconds=CONNECT_TIMEOUT_SECONDS,
        server_id=server.server_id,
    )
    return (
        build_mcp_client(config, secrets, **checked_client_options(refused)),
        values,
        signed_in,
    )


async def _list_tools(
    oauth_service: Any, server: MCPServerRow, refused: list[str], *, require_sign_in: bool
) -> list[dict[str, Any]]:
    client, values, signed_in = await _owner_client(oauth_service, server, refused)
    if require_sign_in and not signed_in:
        await client.close(suppress_cancelled=True)
        raise _ListingFailed("authorization_required")
    try:
        await client.connect()
        if values is not None:
            oauth_service.record_header_values_use(values)
        return [_catalog_entry(item) for item in await client.list_tools()]
    except (MCPClientError, httpx.HTTPError) as exc:
        raise _ListingFailed(failure_code(exc, refused)) from exc
    finally:
        await client.close(suppress_cancelled=True)


@dataclass(frozen=True)
class Probe:
    """A system check of one server: whether its sign-in renews and what it lists."""

    tools: list[dict[str, Any]]
    # None: the sign-in renewed (OAuth) and the listing with it answered.
    error_code: str | None
    needs_authorization: bool = False


async def probe(session_factory: Any, oauth_service: Any, server: MCPServerRow) -> Probe:
    """Check the owner's connection to the server without calling any of its tools.

    An OAuth server first renews its token at the issuer, which proves the sign-in (some
    services list their tools without one), then lists with that token; the listing is
    stored as the catalog. A system check of the owner's own connection, not an agent
    tool call.
    """
    auth = effective_mcp_auth_config(server.auth_config, server.headers or {})
    if auth.type == "oauth2" and oauth_service is not None:
        # The same gate as every request first: a refused group or a grant whose binding
        # changed gets no renewal at the issuer either.
        try:
            usable = await oauth_service.inject_authorization_header(
                user_email=server.owner_email,
                server=server,
                headers={},
                start_authorization_if_required=False,
            )
            if usable.authorization_required:
                return Probe([], "authorization_required", True)
            await oauth_service.refresh_token_for_server(
                user_email=server.owner_email, server=server, force=True, reason="package_check"
            )
        except MCPOAuthError as exc:
            if exc.authorization_required:
                return Probe([], "authorization_required", True)
            return Probe([], "sign_in_refresh_failed")
    catalog = await list_catalog(session_factory, oauth_service, server, require_sign_in=True)
    if catalog.error_code is not None:
        return Probe([], catalog.error_code, catalog.error_code == "authorization_required")
    return Probe(catalog.tools, None)


def failure_code(exc: BaseException, refused: Sequence[str] = ()) -> str:
    """The fixed code of a failed connection to a controller-hosted server.

    ``refused`` holds the codes of what its transports refused.
    """
    if refused:
        return refused[0]
    if isinstance(exc, DestinationRefusedError):
        return "destination_refused"
    if isinstance(exc, RedirectRefusedError):
        return "redirect_refused"
    if isinstance(exc, MCPClientError):
        if exc.authorization_required:
            return "authorization_required"
        return "server_unreachable" if exc.timed_out else "server_unavailable"
    return "server_unreachable"


def _catalog_entry(item: Any) -> dict[str, Any]:
    data = item if isinstance(item, dict) else item.model_dump(mode="json", exclude_none=True)
    return {
        key: data[key]
        for key in ("name", "title", "description", "inputSchema", "outputSchema", "annotations")
        if key in data
    }


async def inventory_tools(
    session_factory: Any,
    oauth_service: Any,
    *,
    owner_email: str,
    acting_user_email: str | None,
    disabled_mcp_servers: Sequence[str] = (),
    conversation_id: str | None = None,
    task_id: str | None = None,
) -> list[ToolDefinition]:
    """The tools of the owner's controller-hosted servers, for a turn that serves the
    owner alone (``serves_only`` for the turn's conversation and task).

    Lists a missing or stale catalog first (in parallel, bounded); a server whose
    listing fails contributes nothing.
    """
    if (
        session_factory is None
        or not acting_user_email
        or acting_user_email != owner_email
        or is_shared_owner_email(owner_email)
    ):
        return []
    async with session_factory() as db:
        if not await serves_only(
            db, user_email=owner_email, conversation_id=conversation_id, task_id=task_id
        ):
            return []
        servers = [
            server
            for server in await db.scalars(
                sa.select(MCPServerRow)
                .where(
                    MCPServerRow.owner_email == owner_email,
                    MCPServerRow.host == HOST_CONTROLLER,
                    MCPServerRow.status == "active",
                )
                .order_by(MCPServerRow.name)
            )
            if f"local_mcp:{server.server_id}" not in disabled_mcp_servers
            and host_problem(server) is None
        ]
        if not servers:
            return []
        ids = [server.server_id for server in servers]
        catalogs = {
            row.server_id: row
            for row in await db.scalars(
                sa.select(MCPControllerCatalogRow).where(MCPControllerCatalogRow.server_id.in_(ids))
            )
        }
        # A member of a shared sign-in lists again when its holder's token changes.
        holders = {
            server.server_id: (await sign_in_group(db, server)).holder.server_id
            for server in servers
        }
        token_changes = dict(
            (
                await db.execute(
                    sa.select(
                        MCPOAuthTokenRow.mcp_server_id, sa.func.max(MCPOAuthTokenRow.updated_at)
                    )
                    .where(
                        MCPOAuthTokenRow.user_email == owner_email,
                        MCPOAuthTokenRow.mcp_server_id.in_(
                            {holders.get(server_id, server_id) for server_id in ids}
                        ),
                    )
                    .group_by(MCPOAuthTokenRow.mcp_server_id)
                )
            ).all()
        )
    now = datetime.now(UTC)
    current: dict[str, list[dict[str, Any]]] = {}
    stale: list[MCPServerRow] = []
    for server in servers:
        catalog = catalogs.get(server.server_id)
        holder_id = holders.get(server.server_id, server.server_id)
        if is_stale(catalog, server, token_changes.get(holder_id), now):
            stale.append(server)
        elif catalog is not None:
            current[server.server_id] = list(catalog.tools or [])
    if stale:
        listed = await asyncio.gather(
            *(list_catalog(session_factory, oauth_service, server) for server in stale)
        )
        for server, catalog in zip(stale, listed, strict=True):
            current[server.server_id] = catalog.tools
    tools: list[ToolDefinition] = []
    for server in servers:
        entries = current.get(server.server_id) or []
        if entries:
            tools.extend(
                tool.model_copy(
                    update={"source": tool.source.model_copy(update={"host": HOST_CONTROLLER})}
                )
                for tool in mcp_tools_to_definitions(
                    server.name,
                    entries,
                    timeout_seconds=server.timeout_seconds,
                    server_id=server.server_id,
                )
            )
    return tools
