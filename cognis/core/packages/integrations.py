"""The resources of integration packages: the owner's MCP servers and channel accounts.

The planner and the applier dispatch these kinds here, one line per site
(``Planner._plan_resource``, ``Planner._removal``, ``Applier.current_expect``,
``Applier._apply``, crash recovery). A setup owns what it made: its ledger records the
server or account under a deterministic ID derived from the plan, so recovery after a
crash finds it again.

Secrets never travel in a plan: values are ``$credential:<id>.<field>`` references to
credentials of the owner, checked to exist and be active when planned and resolved
only where the value is used (the executor's MCP load, the channel adapter's start).
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from typing import TYPE_CHECKING, Any, cast

import sqlalchemy as sa
from pydantic import ValidationError
from sqlalchemy.orm import defer

from cognis.core.controller_mcp import HOST_CONTROLLER, HOST_EXECUTOR
from cognis.core.mcp_oauth import origin_allowed
from cognis.core.mcp_reference_access import (
    MCPReferenceError,
    check_server_references,
    configured_values,
)
from cognis.core.packages.manifest import ChannelAccountSpec, McpServerSpec
from cognis.core.packages.planner import PackageError, canonical_hash
from cognis.models.tool import MCP_SERVER_IDS_KEY, MCPServerConfig
from cognis.store.models import (
    Agent,
    ChannelAccountRow,
    CredentialRow,
    ExecutorRow,
    MCPServerRow,
    PackageConfigurationRow,
    PackageLedgerRow,
)
from cognis.value_refs import InvalidValueReferenceError, parse_value_reference

if TYPE_CHECKING:
    from cognis.core.packages.applier import Applier, Outcome
    from cognis.core.packages.planner import Planner

logger = logging.getLogger(__name__)

INTEGRATION_KINDS = frozenset({"mcp_server", "channel_account"})
# Removed before everything else an integration has (they serve the app's agents).
DELETE_ORDER = {"channel_account": -2, "mcp_server": -1}
# The credentials a resource's setup created (ledger detail and operation payload).
CREATED_KEY = "created_credentials"
# The metadata marker of a credential the setup form saved (NewCredential.svelte).
CREATED_FOR_APP_SETUP = "app_setup"
_SERVER_FIELDS = (
    "name",
    "description",
    "transport",
    "command",
    "args",
    "env",
    "url",
    "headers",
    "auth_config",
    "timeout_seconds",
    "host",
)
_ACCOUNT_FIELDS = (
    "channel_type",
    "display_name",
    "agent_id",
    "config",
    "credential_refs",
    "dm_policy",
    "allowed_senders",
    "enabled",
)


def _identity(plan_id: str, index: int) -> str:
    return uuid.uuid5(uuid.NAMESPACE_URL, f"cognis:package:{plan_id}:{index}").hex


def server_identity(plan_id: str, index: int) -> str:
    """The MCP server ID apply creates for one operation."""
    return "mcp_" + _identity(plan_id, index)


def account_identity(plan_id: str, index: int) -> str:
    """The channel account ID apply creates for one operation."""
    return "ch_" + _identity(plan_id, index)[:20]


def server_digest(row: MCPServerRow, executor_ids: list[str]) -> str:
    """What the setup decides about a server: its fields and where it is assigned."""
    return canonical_hash(
        {
            **{name: getattr(row, name) for name in _SERVER_FIELDS},
            "executors": sorted(executor_ids),
        }
    )


def account_digest(row: ChannelAccountRow) -> str:
    """What the setup decides about a channel account."""
    return canonical_hash({name: getattr(row, name) for name in _ACCOUNT_FIELDS})


def signs_in_with_oauth(manifest: Any) -> bool:
    """Whether a server of the integration signs in with the person's OAuth client."""
    return manifest.integration is not None and any(
        isinstance(spec, McpServerSpec)
        and isinstance(spec.auth, dict)
        and spec.auth.get("type") == "oauth2"
        for spec in manifest.resources
    )


def _invalid(prefix: str, message: str) -> PackageError:
    return PackageError(422, "resource_invalid", f"{prefix}{message}")


async def _check_credentials(db: Any, owner: str, values: list[str], prefix: str) -> None:
    """Every value names a credential of the owner that is active now, or no value at all."""
    for text in values:
        try:
            reference = parse_value_reference(text)
        except InvalidValueReferenceError as exc:
            raise _invalid(prefix, str(exc)) from None
        if reference is None:
            continue
        if reference.kind != "credential":
            raise _invalid(prefix, "an app uses only your credentials, never system secrets.")
        row = await db.scalar(
            sa.select(CredentialRow).where(
                CredentialRow.user_email == owner,
                CredentialRow.credential_id == reference.name,
            )
        )
        if row is None or row.status != "active" or row.revoked_at is not None:
            raise PackageError(
                422,
                "credential_missing",
                f"{prefix}credential {reference.name} does not exist or is not active. "
                "Save it first (request_credential), then review the setup again.",
                details={"credential_id": reference.name},
            )


def _credential_ids(values: list[str]) -> list[str]:
    """The credentials ``values`` name (checked before by ``_check_credentials``)."""
    ids: list[str] = []
    for text in values:
        reference = parse_value_reference(text)
        if reference is not None and reference.kind == "credential" and reference.name not in ids:
            ids.append(reference.name)
    return ids


async def _created_credentials(
    planner: Planner, db: Any, key: str, ledger: Any, ids: list[str]
) -> list[str]:
    """Which of the credentials a resource uses this setup created, so removal deletes them.

    One the ledger entry recorded already stays created. Otherwise a credential counts
    only when the setup form saved it (``created_for``) and no other setup claims it: a
    credential the person had before, or reused from another setup, is kept on removal.
    """
    if not ids:
        return []
    recorded = set(((ledger.detail or {}) if ledger is not None else {}).get(CREATED_KEY) or [])
    marked = {
        row.credential_id
        for row in await db.scalars(
            sa.select(CredentialRow).where(
                CredentialRow.user_email == planner.context.owner_email,
                CredentialRow.credential_id.in_(ids),
            )
        )
        if (row.metadata_json or {}).get("created_for") == CREATED_FOR_APP_SETUP
    }
    claimed: set[str] = set()
    others = await db.execute(
        sa.select(
            PackageLedgerRow.configuration_id,
            PackageLedgerRow.resource_key,
            PackageLedgerRow.detail,
        )
        .join(
            PackageConfigurationRow,
            PackageConfigurationRow.configuration_id == PackageLedgerRow.configuration_id,
        )
        .where(
            PackageConfigurationRow.owner_email == planner.context.owner_email,
            PackageLedgerRow.kind.in_(INTEGRATION_KINDS),
        )
    )
    # Servers of one setup share credentials (a sign-in's client secret): each records
    # it, and the last one removed deletes it.
    this = planner.configuration_identity()
    for configuration_id, _, detail in others:
        if configuration_id != this:
            claimed.update((detail or {}).get(CREATED_KEY) or [])
    return [item for item in ids if item in recorded or (item in marked and item not in claimed)]


async def _owner_executor(db: Any, owner: str, executor_id: Any, prefix: str) -> str:
    row = (
        await db.get(ExecutorRow, executor_id, options=[defer(ExecutorRow.observed_tools)])
        if isinstance(executor_id, str)
        else None
    )
    if (
        row is None
        or row.owner_email != owner
        or row.executor_type != "websocket"
        or row.status != "active"
    ):
        raise _invalid(prefix, "choose one of your own connected executors for the server.")
    return str(row.executor_id)


async def _assigned_to(db: Any, owner: str, server_id: str) -> list[str]:
    rows = await db.execute(
        sa.select(ExecutorRow.executor_id, ExecutorRow.config).where(
            ExecutorRow.owner_email == owner, ExecutorRow.executor_type == "websocket"
        )
    )
    return sorted(
        executor_id
        for executor_id, config in rows
        if server_id in ((config or {}).get(MCP_SERVER_IDS_KEY) or [])
    )


# -- planning ----------------------------------------------------------------------------


async def plan_resource(
    planner: Planner, spec: McpServerSpec | ChannelAccountSpec, key: str, context: dict[str, Any]
) -> dict[str, Any]:
    """The operation that brings one integration resource to its desired state."""
    if isinstance(spec, McpServerSpec):
        return await _plan_server(planner, spec, key, context)
    return await _plan_account(planner, spec, key, context)


def _group_scopes(planner: Planner, context: dict[str, Any], group: str) -> list[str]:
    """The scopes of every server of ``group`` this setup makes, in manifest order."""
    scopes: list[str] = []
    for spec in planner.manifest.resources:
        if not isinstance(spec, McpServerSpec) or spec.for_each is not None:
            continue
        if spec.when is not None and not planner.evaluate(spec.when, context, f"{spec.key}.when"):
            continue
        auth = planner.evaluate(spec.auth, context, f"{spec.key}.auth")
        if isinstance(auth, dict) and auth.get("authorization_group") == group:
            scopes.extend(
                scope
                for scope in auth.get("scopes") or []
                if isinstance(scope, str) and scope not in scopes
            )
    return scopes


async def _plan_server(
    planner: Planner, spec: McpServerSpec, key: str, context: dict[str, Any]
) -> dict[str, Any]:
    prefix = f"{planner.manifest.name}: {key}: "
    if spec.transport == "stdio" and planner.context.published:
        # Store and instance releases are remote-only: a local server runs code on the
        # person's executor, which only a package shipped with Cognis may ask for.
        raise PackageError(
            422,
            "integration_local_server",
            f"{prefix}only an integration shipped with Cognis can run a local server.",
        )
    fields = {
        name: planner.evaluate(getattr(spec, source), context, f"{key}.{source}")
        for name, source in (
            ("name", "name"),
            ("description", "description"),
            ("command", "command"),
            ("args", "args"),
            ("env", "env"),
            ("url", "url"),
            ("headers", "headers"),
            ("auth_config", "auth"),
        )
    }
    fields["transport"] = spec.transport
    fields["timeout_seconds"] = spec.timeout_seconds
    auth = fields["auth_config"]
    if isinstance(auth, dict) and isinstance(auth.get("authorization_group"), str):
        # One sign-in for the setup's servers of a group: the group is this setup's
        # own (a second setup signs in separately), and each server asks for every
        # scope of the group, so the one consent covers all of them.
        group = auth["authorization_group"]
        fields["auth_config"] = {
            **auth,
            "authorization_group": f"{planner.configuration_identity()}:{group}",
            "scopes": _group_scopes(planner, context, group),
        }
    # A local server runs on the owner's executor; the controller lists and calls a
    # remote one for its owner, whatever executor a turn uses (core/controller_mcp.py).
    local = spec.transport == "stdio"
    fields["host"] = HOST_EXECUTOR if local else HOST_CONTROLLER
    executor = planner.evaluate(spec.executor, context, f"{key}.executor") if local else None
    try:
        # Without auth, headers mean static headers (``effective_mcp_auth_config``).
        config = MCPServerConfig.model_validate(
            {name: value for name, value in fields.items() if value is not None}
        )
    except ValidationError as exc:
        reason = exc.errors()[0]["msg"]
        raise _invalid(prefix, f"the server settings are not valid ({reason}).") from None
    auth_type = config.auth_config.type if config.auth_config else "none"
    if auth_type not in {"none", "oauth2", "static_headers"}:
        # A token goes into headers as a credential reference; sign-in is OAuth.
        raise _invalid(prefix, "an app's server signs in with OAuth or a header credential.")
    try:
        check_server_references(config, shared=False)
    except MCPReferenceError as exc:
        raise _invalid(prefix, exc.message) from None
    if config.auth_config is not None and config.auth_config.authorization_group is not None:
        origins = config.auth_config.member_origins
        if not origins:
            raise _invalid(prefix, "a server that shares a sign-in declares its member_origins.")
        if not origin_allowed(config.url or "", origins):
            raise _invalid(prefix, "the server's address is outside its sign-in's member_origins.")
    fields.update(
        command=config.command,
        url=config.url,
        args=list(config.args),
        env=dict(config.env),
        headers=dict(config.headers),
        # Stored as the MCP routes store it: static headers are implied by the headers.
        auth_config=(
            config.auth_config.model_dump(mode="json")
            if config.auth_config is not None and auth_type == "oauth2"
            else None
        ),
    )
    owner = planner.context.owner_email
    ledger = planner.context.ledger.get(key)
    async with planner.reader.factory() as db:
        await _check_credentials(db, owner, [text for _, text in configured_values(config)], prefix)
        executor_id = await _owner_executor(db, owner, executor, prefix) if local else None
        if config.auth_config is not None and config.auth_config.oauth_executor_id:
            # The sign-in's loopback runs on this executor: it must be the owner's own.
            await _owner_executor(db, owner, config.auth_config.oauth_executor_id, prefix)
        row = await db.get(MCPServerRow, ledger.resource_id) if ledger is not None else None
        if row is not None and row.owner_email != owner:
            row = None
        rival = await db.scalar(
            sa.select(MCPServerRow.server_id).where(
                MCPServerRow.owner_email == owner,
                MCPServerRow.name == config.name,
                MCPServerRow.server_id != (row.server_id if row is not None else ""),
            )
        )
        assigned = await _assigned_to(db, owner, row.server_id) if row is not None else []
        created = await _created_credentials(
            planner,
            db,
            key,
            ledger,
            _credential_ids([text for _, text in configured_values(config)]),
        )
    if rival is not None:
        raise PackageError(
            409,
            "integration_name_taken",
            f"{prefix}you already have an MCP server named {config.name}. Rename or remove "
            "it, or give this one another name.",
            details={"server_id": rival},
        )
    payload = {**fields, "name": config.name, "executor_id": executor_id, CREATED_KEY: created}
    targets = [executor_id] if executor_id is not None else []
    desired = canonical_hash(
        {**{name: payload[name] for name in _SERVER_FIELDS}, "executors": targets}
    )
    current = server_digest(row, assigned) if row is not None else None
    title = f"MCP server {config.name}"
    risk = "runs_code" if spec.transport == "stdio" else "grants_access"
    base = {"resource_key": key, "kind": "mcp_server", "title": title, "payload": payload}
    if row is None:
        return {
            **base,
            "action": "create",
            "resource_id": None,
            "summary": (
                "Add a local MCP server on your executor."
                if spec.transport == "stdio"
                else f"Connect {config.url} as an MCP server your agents can use."
            ),
            "risk": risk,
            "detail": "created",
            "expect": {"digest": None, "name_free": True},
        }
    if current == desired:
        return {
            **base,
            "action": "noop",
            "resource_id": row.server_id,
            "summary": "Up to date.",
            "expect": {"digest": current},
        }
    return {
        **base,
        "action": "update",
        "resource_id": row.server_id,
        "summary": "Change the MCP server's settings.",
        "diff": [
            {"path": f"/{name}", "from": getattr(row, name), "to": payload[name]}
            for name in _SERVER_FIELDS
            if getattr(row, name) != payload[name]
        ]
        + (
            [{"path": "/executors", "from": assigned, "to": targets}] if assigned != targets else []
        ),
        "risk": risk,
        "detail": "updated",
        "expect": {"digest": current},
    }


async def _plan_account(
    planner: Planner, spec: ChannelAccountSpec, key: str, context: dict[str, Any]
) -> dict[str, Any]:
    from cognis.channels.registry import get_channel_meta, settings_with_defaults

    prefix = f"{planner.manifest.name}: {key}: "
    meta = get_channel_meta(spec.channel_type)
    if meta is None or spec.channel_type == "web":
        raise _invalid(prefix, f"unknown channel type {spec.channel_type}.")
    value = {
        name: planner.evaluate(getattr(spec, name), context, f"{key}.{name}")
        for name in (
            "display_name",
            "agent_id",
            "credentials",
            "settings",
            "dm_policy",
            "allowed_senders",
            "enabled",
        )
    }
    credentials = value["credentials"]
    if not isinstance(credentials, dict) or not all(
        isinstance(item, str) for item in credentials.values()
    ):
        raise _invalid(prefix, "credentials map each channel field to a credential.")
    known = {field.name for field in meta.credential_fields}
    if unknown := sorted(set(credentials) - known):
        raise _invalid(prefix, f"{meta.label} has no credential field {unknown[0]}.")
    if missing := sorted(
        field.name
        for field in meta.credential_fields
        if field.required and field.name not in credentials
    ):
        raise _invalid(prefix, f"{meta.label} needs the credential {missing[0]}.")
    for name, text in credentials.items():
        reference = parse_value_reference(text)
        if reference is None or reference.kind != "credential" or reference.prefix:
            raise _invalid(prefix, f"{name} must be one of your credentials.")
    owner = planner.context.owner_email
    ledger = planner.context.ledger.get(key)
    async with planner.reader.factory() as db:
        await _check_credentials(db, owner, list(credentials.values()), prefix)
        agent = (
            await db.get(Agent, value["agent_id"]) if isinstance(value["agent_id"], str) else None
        )
        row = await db.get(ChannelAccountRow, ledger.resource_id) if ledger is not None else None
        created = await _created_credentials(
            planner, db, key, ledger, _credential_ids(list(credentials.values()))
        )
    if agent is None or agent.owner_email != owner or agent.status != "active":
        raise _invalid(prefix, "choose one of your agents to answer on the channel.")
    if row is not None and row.user_email != owner:
        row = None
    payload = {
        "channel_type": spec.channel_type,
        "display_name": str(value["display_name"]),
        "agent_id": value["agent_id"],
        "config": settings_with_defaults(meta, value["settings"]),
        "credential_refs": dict(credentials),
        "dm_policy": value["dm_policy"],
        "allowed_senders": list(value["allowed_senders"] or []),
        "enabled": bool(value["enabled"]),
    }
    title = f"{meta.label} account {payload['display_name']}"
    base = {
        "resource_key": key,
        "kind": "channel_account",
        "title": title,
        "payload": {**payload, CREATED_KEY: created},
    }
    if row is None:
        return {
            **base,
            "action": "create",
            "resource_id": None,
            "summary": f"Connect {meta.label} so people can talk to your agent there.",
            "risk": "grants_access",
            "detail": "created",
            "expect": {"digest": None},
        }
    current = account_digest(row)
    if current == canonical_hash(payload):
        return {
            **base,
            "action": "noop",
            "resource_id": row.account_id,
            "summary": "Up to date.",
            "expect": {"digest": current},
        }
    return {
        **base,
        "action": "update",
        "resource_id": row.account_id,
        "summary": f"Change the {meta.label} account.",
        "diff": [
            {"path": f"/{name}", "from": getattr(row, name), "to": payload[name]}
            for name in _ACCOUNT_FIELDS
            if getattr(row, name) != payload[name]
        ],
        "risk": "grants_access",
        "detail": "updated",
        "expect": {"digest": current},
    }


async def removal(planner: Planner, key: str, ledger: Any) -> dict[str, Any]:
    """The operation that deletes what the setup made, or forgets what is already gone."""
    common = {"resource_key": key, "kind": ledger.kind, "resource_id": ledger.resource_id}
    owner = planner.context.owner_email
    async with planner.reader.factory() as db:
        if ledger.kind == "mcp_server":
            row = await db.get(MCPServerRow, ledger.resource_id)
            live = (
                server_digest(row, await _assigned_to(db, owner, row.server_id))
                if row is not None and row.owner_email == owner
                else None
            )
            name = f"MCP server {row.name}" if live else "MCP server"
        else:
            account = await db.get(ChannelAccountRow, ledger.resource_id)
            live = (
                account_digest(account)
                if account is not None and account.user_email == owner
                else None
            )
            name = f"Channel account {account.display_name}" if live else "Channel account"
    if live is None:
        return {
            **common,
            "action": "kept",
            "title": name,
            "summary": "Already gone. Stop tracking it.",
            "payload": {},
            "detail": "detached",
        }
    created = list((ledger.detail or {}).get(CREATED_KEY) or [])
    return {
        **common,
        "action": "delete",
        "title": name,
        "summary": "Disconnect and delete it; your agents stop using it."
        + (
            " The credentials saved for it go too, unless something else uses them."
            if created
            else ""
        ),
        "payload": {CREATED_KEY: created},
        "expect": {"digest": live},
    }


# -- applying ----------------------------------------------------------------------------


async def current_expect(applier: Applier, op: dict[str, Any]) -> dict[str, Any]:
    """The live state an integration operation's ``expect`` describes."""
    async with applier.factory() as db:
        state = await _live_digest(db, applier.owner, op["kind"], op["resource_id"])
        if "name_free" not in op["expect"]:
            return {"digest": state}
        taken = await db.scalar(
            sa.select(MCPServerRow.server_id).where(
                MCPServerRow.owner_email == applier.owner,
                MCPServerRow.name == op["payload"]["name"],
            )
        )
    return {"digest": state, "name_free": taken is None}


async def _live_digest(db: Any, owner: str, kind: str, resource_id: str | None) -> str | None:
    if resource_id is None:
        return None
    if kind == "mcp_server":
        row = await db.get(MCPServerRow, resource_id, with_for_update=True)
        if row is None or row.owner_email != owner:
            return None
        return server_digest(row, await _assigned_to(db, owner, resource_id))
    account = await db.get(ChannelAccountRow, resource_id, with_for_update=True)
    if account is None or account.user_email != owner:
        return None
    return account_digest(account)


async def unrecorded(applier: Applier, op: dict[str, Any]) -> tuple[str, Any] | None:
    """What an interrupted create made (only it produces the ID), and its ledger write."""
    if op["action"] != "create":
        return None
    identity = (server_identity if op["kind"] == "mcp_server" else account_identity)(
        applier.plan_id, op["index"]
    )
    async with applier.factory() as db:
        digest = await _live_digest(db, applier.owner, op["kind"], identity)
        await db.rollback()
    if digest is None:
        return None
    return identity, applier._ledger_upsert(  # noqa: SLF001
        op, identity, digest=digest, detail=_ledger_detail(op)
    )


async def apply(applier: Applier, op: dict[str, Any], payload: dict[str, Any]) -> Outcome:
    """Create, change or delete one MCP server or channel account of the owner."""
    from cognis.core.packages.applier import OperationStale, Outcome

    if op["action"] == "noop":
        return Outcome({"resource_id": op["resource_id"]}, None)
    kind = op["kind"]
    resource_id = (
        op["resource_id"]
        if op["action"] != "create"
        else (server_identity if kind == "mcp_server" else account_identity)(
            applier.plan_id, op["index"]
        )
    )
    touched: list[str] = []
    releases: list[Any] = []
    async with applier.factory() as db:
        await applier.fence(db)
        if await _live_digest(db, applier.owner, kind, op["resource_id"]) != op["expect"].get(
            "digest"
        ):
            raise OperationStale("It changed since your review.")
        if kind == "mcp_server" and op["action"] == "delete":
            releases = await forget_server_sign_in(
                applier.runtime.mcp_oauth_service, db, applier.owner, resource_id
            )
        if kind == "mcp_server":
            touched = await _write_server(db, applier.owner, op["action"], resource_id, payload)
        else:
            await _write_account(db, applier.owner, op["action"], resource_id, payload)
        if op["action"] == "delete":
            await _delete_created_credentials(applier, db, payload.get(CREATED_KEY) or [])
        await db.commit()
    if releases:
        await applier.runtime.mcp_oauth_service.release_forgotten(releases)
    await _settle_runtime(applier, kind, op["action"], resource_id, touched)
    if op["action"] == "delete":
        return Outcome({"resource_id": resource_id}, applier._ledger_delete(op))  # noqa: SLF001
    async with applier.factory() as db:
        digest = await _live_digest(db, applier.owner, kind, resource_id)
        await db.rollback()
    return Outcome(
        {"resource_id": resource_id},
        applier._ledger_upsert(  # noqa: SLF001
            op, resource_id, digest=digest, detail=_ledger_detail(op)
        ),
    )


def _ledger_detail(op: dict[str, Any]) -> dict[str, Any] | None:
    """What the ledger remembers of a resource: the sign-in group a server is a member
    of with the origins and scopes its plan reviewed, and the credentials the setup
    created for it.

    Only this entry makes a server a member of its setup's shared sign-in
    (``mcp_oauth.group_members``); a server named into the group any other way signs in
    alone. The sign-in checks addresses and asks for scopes from here, never from the
    server row an agent or the person may edit.
    """
    detail: dict[str, Any] = {}
    auth = op["payload"].get("auth_config") if op["kind"] == "mcp_server" else None
    group = auth.get("authorization_group") if isinstance(auth, dict) else None
    if isinstance(group, str) and isinstance(auth, dict):
        detail["authorization_group"] = group
        detail["member_origins"] = list(auth.get("member_origins") or [])
        detail["scopes"] = list(auth.get("scopes") or [])
    if created := op["payload"].get(CREATED_KEY):
        detail[CREATED_KEY] = list(created)
    return detail or None


def _names_credential(value: Any, credential_id: str) -> bool:
    pattern = re.compile(rf"\$credential:{re.escape(credential_id)}(?![A-Za-z0-9_-])")
    return pattern.search(json.dumps(value, sort_keys=True)) is not None


async def _delete_created_credentials(applier: Applier, db: Any, ids: list[str]) -> None:
    """Delete the credentials a removed resource's setup created, in its transaction.

    A credential stays while anything else of the owner names it: another MCP server or
    channel account, or another setup's form.
    """
    if not ids:
        return
    owner = applier.owner
    servers = await db.execute(
        sa.select(
            MCPServerRow.headers, MCPServerRow.env, MCPServerRow.auth_config, MCPServerRow.args
        ).where(MCPServerRow.owner_email == owner)
    )
    used: list[Any] = [list(row) for row in servers]
    used.extend(
        await db.scalars(
            sa.select(ChannelAccountRow.credential_refs).where(
                ChannelAccountRow.user_email == owner
            )
        )
    )
    used.extend(
        await db.scalars(
            sa.select(PackageConfigurationRow.config).where(
                PackageConfigurationRow.owner_email == owner,
                PackageConfigurationRow.status != "removed",
                PackageConfigurationRow.configuration_id != applier.configuration_id,
            )
        )
    )
    for credential_id in ids:
        if any(_names_credential(value, credential_id) for value in used):
            continue
        await applier.runtime.credentials.delete_credential_in(db, credential_id, owner)


async def _set_assignment(db: Any, owner: str, server_id: str, keep: str | None) -> list[str]:
    """Assign the server to ``keep`` only (none when deleting); the executors changed."""
    changed = []
    rows = (
        await db.scalars(
            sa.select(ExecutorRow)
            .where(ExecutorRow.owner_email == owner, ExecutorRow.executor_type == "websocket")
            .options(defer(ExecutorRow.observed_tools))
            .with_for_update()
        )
    ).all()
    for row in rows:
        ids = list((row.config or {}).get(MCP_SERVER_IDS_KEY) or [])
        wanted = row.executor_id == keep
        if wanted == (server_id in ids):
            continue
        ids = [*ids, server_id] if wanted else [item for item in ids if item != server_id]
        row.config = {**(row.config or {}), MCP_SERVER_IDS_KEY: ids}
        row.desired_config_version = int(row.desired_config_version or 0) + 1
        changed.append(row.executor_id)
    return changed


async def forget_server_sign_in(service: Any, db: Any, owner: str, server_id: str) -> list[Any]:
    """Remove a server's sign-in state in ``db``'s transaction, before the server goes.

    Its tokens and sign-in attempts reference the server. Without an OAuth service (no
    key, so no sign-in could exist) a remaining row fails the delete visibly.
    """
    if service is None:
        return []
    return cast(list[Any], await service.forget_server(db, owner_email=owner, server_id=server_id))


async def _write_server(
    db: Any, owner: str, action: str, server_id: str, payload: dict[str, Any]
) -> list[str]:
    if action == "delete":
        changed = await _set_assignment(db, owner, server_id, None)
        await db.execute(
            sa.delete(MCPServerRow).where(
                MCPServerRow.server_id == server_id, MCPServerRow.owner_email == owner
            )
        )
        return changed
    values = {name: payload[name] for name in _SERVER_FIELDS}
    if action == "create":
        db.add(MCPServerRow(server_id=server_id, owner_email=owner, status="active", **values))
        await db.flush()
    else:
        await db.execute(
            sa.update(MCPServerRow)
            .where(MCPServerRow.server_id == server_id, MCPServerRow.owner_email == owner)
            .values(**values)
        )
    keep = payload["executor_id"]
    changed = await _set_assignment(db, owner, server_id, keep)
    # A changed server reloads on the executor that keeps it, even when its assignment
    # stayed the same.
    return sorted({*changed, *([keep] if keep is not None else [])})


async def _write_account(
    db: Any, owner: str, action: str, account_id: str, payload: dict[str, Any]
) -> None:
    from cognis.channels.registry import get_channel_meta
    from cognis.store.queries import create_channel_account, delete_channel_account

    if action == "delete":
        await delete_channel_account(db, account_id)
        return
    if action == "create":
        meta = get_channel_meta(payload["channel_type"])
        assert meta is not None
        row = await create_channel_account(
            db,
            account_id=account_id,
            channel_type=payload["channel_type"],
            display_name=payload["display_name"],
            agent_id=payload["agent_id"],
            user_email=owner,
            config=payload["config"],
            credential_refs=payload["credential_refs"],
            allowed_senders=payload["allowed_senders"],
            dm_policy=payload["dm_policy"],
            webhook_secret=uuid.uuid4().hex if meta.connection_mode == "webhook" else None,
        )
        row.enabled = payload["enabled"]
        return
    await db.execute(
        sa.update(ChannelAccountRow)
        .where(ChannelAccountRow.account_id == account_id, ChannelAccountRow.user_email == owner)
        .values(**{name: payload[name] for name in _ACCOUNT_FIELDS if name != "channel_type"})
    )


async def _settle_runtime(
    applier: Applier, kind: str, action: str, resource_id: str, executors: list[str]
) -> None:
    """Tell the runtime about the committed change; it reconciles by itself if this fails."""
    runtime = applier.runtime
    if kind == "mcp_server":
        if runtime.reconfigure_executor is not None:
            for executor_id in executors:
                runtime.reconfigure_executor(executor_id)
        return
    manager = runtime.channel_manager() if runtime.channel_manager is not None else None
    if manager is None:
        return
    try:
        if action == "delete":
            await manager.stop_account(resource_id)
        else:
            await manager.restart_account(resource_id)
    except Exception:
        # The account is stored; the person sees its status and can start it again.
        logger.warning(
            "package channel account runtime change failed",
            extra={"extra_data": {"account_id": resource_id, "action": action}},
            exc_info=True,
        )
