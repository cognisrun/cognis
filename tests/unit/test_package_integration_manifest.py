"""Integration packages and capability requirements in ``cognis-package.json``."""

from __future__ import annotations

import copy
from typing import Any

import pytest
from pydantic import ValidationError

from cognis.core.packages.manifest import PackageManifest

_SERVER = {
    "key": "mcp",
    "kind": "mcp_server",
    "name": "example-mail",
    "transport": "streamable_http",
    "url": "https://mcp.example.org/mcp",
    "auth": {"type": "oauth2"},
}
_INTEGRATION = {
    "schema_version": 1,
    "id": "test.example-mail",
    "name": "Example Mail",
    "publisher": "test",
    "version": "1.0.0",
    "license": "MIT",
    "summary": "Synthetic integration",
    "config_schema": {"type": "object"},
    "integration": {
        "provides": {
            "email": {
                "resource": "mcp",
                "operations": {"search_messages": "find_mail", "send_message": "send_mail"},
            }
        },
        "checks": [
            {"key": "tools", "kind": "tools_present", "resource": "mcp"},
        ],
    },
    "resources": [_SERVER],
}


def _integration(**changes: Any) -> dict[str, Any]:
    manifest = copy.deepcopy(_INTEGRATION)
    manifest.update(changes)
    return manifest


def test_integration_manifest_is_an_integration() -> None:
    manifest = PackageManifest.model_validate(_integration())

    assert manifest.kind == "integration"
    assert manifest.integration is not None
    assert manifest.integration.provides["email"].operations["search_messages"] == "find_mail"


def test_app_requires_core_capability_operations() -> None:
    app = _integration(id="test.digest", integration=None, resources=[])
    app["requires"] = {
        "calendar": {"operations": ["list_events"], "enabled_by": "sources.calendar"},
        "email": {"operations": ["search_messages"]},
    }

    manifest = PackageManifest.model_validate(app)

    assert manifest.kind == "skill"
    assert manifest.requires["calendar"].enabled_by == "sources.calendar"


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (
            lambda m: m["integration"]["provides"].update({"weather": {"resource": "mcp"}}),
            "unknown capability 'weather'",
        ),
        (
            lambda m: m["integration"]["provides"]["email"]["operations"].update(
                {"archive_everything": "archive"}
            ),
            "unknown operation 'archive_everything'",
        ),
        (
            lambda m: m["integration"]["provides"]["email"].update({"resource": "missing"}),
            "resource must name an mcp_server or channel_account",
        ),
        (
            lambda m: m["integration"]["checks"][0].update({"kind": "channel_status"}),
            "needs a channel_account resource",
        ),
        (
            lambda m: m.update(integration=None),
            "only an integration package makes MCP servers",
        ),
        (
            lambda m: m["resources"][0].update(
                {"transport": "stdio", "executor": {"$eval": "config.executor_id"}}
            ),
            "a stdio server needs a command",
        ),
        (
            # A local server runs on the owner's executor.
            lambda m: m["resources"][0].update({"transport": "stdio", "command": "tasks-mcp"}),
            "a local MCP server needs an executor",
        ),
        (
            # The controller runs a remote one.
            lambda m: m["resources"][0].update({"executor": {"$eval": "config.executor_id"}}),
            "a remote MCP server runs on the controller",
        ),
        (
            # A check never calls a tool of the service.
            lambda m: m["integration"]["checks"][0].update({"call_tool": "list_tasks"}),
            "call_tool\n  Extra inputs are not permitted",
        ),
    ],
)
def test_integration_manifest_refuses_inconsistent_declarations(change: Any, message: str) -> None:
    manifest = _integration()
    change(manifest)

    with pytest.raises(ValidationError, match=message):
        PackageManifest.model_validate(manifest)


def test_publisher_capability_declares_its_read_only_operations() -> None:
    manifest = _integration()
    manifest["integration"]["provides"] = {
        "test.invoices": {
            "resource": "mcp",
            "operations": {"list_invoices": "list", "pay_invoice": "pay"},
            "read_only": ["list_invoices"],
        }
    }

    assert PackageManifest.model_validate(manifest).kind == "integration"

    manifest["integration"]["provides"]["test.invoices"]["read_only"] = ["refund"]
    with pytest.raises(ValidationError, match="read_only must list operations it provides"):
        PackageManifest.model_validate(manifest)


def test_requirement_names_known_operations() -> None:
    app = _integration(id="test.digest", integration=None, resources=[])
    app["requires"] = {"calendar": {"operations": ["teleport"]}}

    with pytest.raises(ValidationError, match="unknown operation 'teleport'"):
        PackageManifest.model_validate(app)


def test_channel_integration_serves_messaging() -> None:
    manifest = _integration(
        resources=[
            {
                "key": "bot",
                "kind": "channel_account",
                "channel_type": "telegram",
                "display_name": "Telegram",
                "agent_id": {"$eval": "config.agent"},
                "credentials": {"bot_token": {"$eval": "config.bot_token"}},
            }
        ],
        integration={
            "provides": {"messaging": {"resource": "bot"}},
            "checks": [{"key": "connects", "kind": "channel_status", "resource": "bot"}],
        },
    )

    assert PackageManifest.model_validate(manifest).kind == "integration"
