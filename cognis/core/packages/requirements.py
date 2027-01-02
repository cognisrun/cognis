"""What an app needs from the person's integrations (``requires``), and which one serves it.

An app names capabilities with the operations it uses; an integration setup of the same
owner whose package provides the capability with all of them can serve it. The app's
form gets one platform field per requirement, ``integrations.<capability>`` (widget
``integration``); the person's choice is kept there, and a plan fills it in when exactly
one integration fits. The resources' context then has ``integrations.<capability>``:
the chosen setup, the MCP server that serves the capability and the tool each
operation calls (``tools``: ``mcp-server:<server>:<tool>``, the selector tool overrides
take; ``names``: the tool's own name, for prompts).

An app is not blocked without one: a requirement left unbound keeps what the app did
before integrations existed (its agent uses its own tools), so setups that reach their
services some other way keep working. The plan says so.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import sqlalchemy as sa

from cognis.core.packages.capabilities import core_capability
from cognis.core.packages.manifest import LoadedPackage, PackageManifest, RequirementSpec
from cognis.core.packages.planner import PackageError
from cognis.store.models import MCPServerRow, PackageConfigurationRow, PackageLedgerRow

FIELD = "integrations"
WIDGET = "integration"


@dataclass(frozen=True)
class Offer:
    """One integration setup of the owner: the capabilities it serves and how."""

    configuration_id: str
    title: str
    # capability -> (server name or None for a channel account, operation -> tool name)
    serves: dict[str, tuple[str | None, dict[str, str]]] = field(default_factory=dict)


def enabled(requirement: RequirementSpec, config: dict[str, Any]) -> bool:
    """Whether the config turns the requirement on (always without ``enabled_by``)."""
    if requirement.enabled_by is None:
        return True
    value: Any = config
    for part in requirement.enabled_by.split("."):
        value = value.get(part) if isinstance(value, dict) else None
    return value is True


def with_field(schema: dict[str, Any], manifest: PackageManifest) -> dict[str, Any]:
    """``schema`` with the platform ``integrations`` field when the app requires any."""
    if not manifest.requires:
        return schema
    properties = {}
    for name, requirement in manifest.requires.items():
        capability = core_capability(name)
        properties[name] = {
            "type": "string",
            "title": requirement.title or (capability.title if capability else name),
            "x-cognis": WIDGET,
            "x-cognis-capability": name,
        }
    return {
        **schema,
        "properties": {
            **schema.get("properties", {}),
            FIELD: {
                "type": "object",
                "title": "Connections",
                "description": "Which of your integrations the app reads through.",
                "properties": properties,
                "additionalProperties": False,
            },
        },
    }


async def offers(
    db: Any, pinned: Sequence[tuple[PackageConfigurationRow, LoadedPackage | None]]
) -> list[Offer]:
    """The integrations among the owner's setups (``pinned``: each with its package)."""
    found = [
        (row, package.manifest.integration)
        for row, package in pinned
        if package is not None
        and package.manifest.integration is not None
        and row.status != "removed"
    ]
    if not found:
        return []
    ledger: dict[tuple[str, str], PackageLedgerRow] = {
        (item.configuration_id, item.resource_key): item
        for item in await db.scalars(
            sa.select(PackageLedgerRow).where(
                PackageLedgerRow.configuration_id.in_([row.configuration_id for row, _ in found])
            )
        )
    }
    server_ids = [item.resource_id for item in ledger.values() if item.kind == "mcp_server"]
    names = dict(
        (
            await db.execute(
                sa.select(MCPServerRow.server_id, MCPServerRow.name).where(
                    MCPServerRow.server_id.in_(server_ids)
                )
            )
        ).all()
    )
    result = []
    for row, integration in found:
        serves: dict[str, tuple[str | None, dict[str, str]]] = {}
        for capability, provided in integration.provides.items():
            item = ledger.get((row.configuration_id, provided.resource))
            if item is None:
                continue
            server = names.get(item.resource_id) if item.kind == "mcp_server" else None
            if item.kind == "mcp_server" and server is None:
                continue
            serves[capability] = (server, dict(provided.operations))
        result.append(Offer(row.configuration_id, row.title, serves))
    return result


def fitting(offers: Sequence[Offer], name: str, requirement: RequirementSpec) -> list[Offer]:
    """The offers that serve the capability with every operation the app uses."""
    return [
        offer
        for offer in offers
        if name in offer.serves
        and all(operation in offer.serves[name][1] for operation in requirement.operations)
    ]


def bind(
    manifest: PackageManifest, config: dict[str, Any], offers: Sequence[Offer]
) -> tuple[dict[str, Any], list[str]]:
    """The ``integrations`` context of a plan, and its warnings.

    Fills ``config[integrations]`` in where exactly one integration fits; an unbound
    requirement is ``None`` in the context.
    """
    chosen: dict[str, Any] = config.get(FIELD) or {}
    context: dict[str, Any] = {}
    warnings: list[str] = []
    for name, requirement in manifest.requires.items():
        if not enabled(requirement, config):
            chosen.pop(name, None)
            context[name] = None
            continue
        candidates = fitting(offers, name, requirement)
        picked = next((o for o in candidates if o.configuration_id == chosen.get(name)), None)
        if chosen.get(name) and picked is None:
            raise PackageError(
                422,
                "integration_not_found",
                "The chosen connection is gone or no longer does what this app needs. "
                "Choose another one.",
                details={"errors": [{"path": f"/{FIELD}/{name}", "message": "Choose again."}]},
            )
        if picked is None and len(candidates) > 1:
            raise PackageError(
                422,
                "integration_ambiguous",
                "Several of your connections can do this. Choose the one this app uses.",
                details={
                    "errors": [{"path": f"/{FIELD}/{name}", "message": "Choose one."}],
                    "candidates": [o.configuration_id for o in candidates],
                },
            )
        if picked is None and candidates:
            picked = candidates[0]
            chosen[name] = picked.configuration_id
        if picked is None:
            warnings.append(
                f"No connection of yours provides {name}. The app's agent uses its own "
                "tools for it; set up a connection to make it dependable."
            )
            context[name] = None
            continue
        server, operations = picked.serves[name]
        context[name] = {
            "configuration_id": picked.configuration_id,
            "title": picked.title,
            "server": server,
            "tools": {
                operation: f"mcp-server:{server}:{operations[operation]}"
                for operation in requirement.operations
                if server is not None
            },
            "names": {operation: operations[operation] for operation in requirement.operations},
        }
    if chosen:
        config[FIELD] = chosen
    else:
        config.pop(FIELD, None)
    return context, warnings
