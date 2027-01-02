"""The executor's operating mode, set on its host and enforced by the executor itself.

``COGNIS_EXECUTOR_MODE=inference`` makes an executor serve inference only: harness sessions
and local inference. It registers no tools, starts no browser, MCP server or channel, and
refuses every other request, whatever the controller sends. Nothing the controller does can
turn the mode off; only the host's environment can.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from enum import StrEnum
from typing import Any

from cognis.models.tool import INFERENCE_EXECUTOR_MODE
from cognis.providers.llm.harness_contracts import HARNESS_RUNTIME_CONFIG_KEY

EXECUTOR_MODE_ENV = "COGNIS_EXECUTOR_MODE"

# JSON-RPC error code of a request an inference-only executor refuses.
INFERENCE_ONLY_RPC_ERROR_CODE = -32046


class ExecutorMode(StrEnum):
    """What an executor process may do."""

    STANDARD = "standard"
    INFERENCE = INFERENCE_EXECUTOR_MODE


def executor_mode_from_environment(environ: Mapping[str, str] | None = None) -> ExecutorMode:
    """Read the mode from the host environment; an unknown value stops the executor."""

    raw = (os.environ if environ is None else environ).get(EXECUTOR_MODE_ENV, "")
    value = raw.strip().lower()
    if not value:
        return ExecutorMode.STANDARD
    try:
        return ExecutorMode(value)
    except ValueError:
        allowed = ", ".join(mode.value for mode in ExecutorMode)
        raise ValueError(
            f"{EXECUTOR_MODE_ENV}={raw!r} is not valid; use one of: {allowed}"
        ) from None


def inference_only_configure_params(params: dict[str, Any]) -> dict[str, Any]:
    """Keep only what inference needs from an ``executor.configure`` request.

    Tools, tool groups, MCP servers, skills, secrets and web settings are dropped, and the
    browser, language servers and OfficeCLI are switched off. Harness and local inference
    settings stay, except harness executable paths: only the executor's own pinned
    installs run.
    """

    config = params.get("config")
    inference_config = dict(config) if isinstance(config, dict) else {}
    harness = inference_config.get(HARNESS_RUNTIME_CONFIG_KEY)
    if isinstance(harness, dict):
        # The controller does not choose what runs on this host: only the executor's own
        # pinned harness installs are used.
        inference_config[HARNESS_RUNTIME_CONFIG_KEY] = {
            key: value
            for key, value in harness.items()
            if key not in {"claude_code_path", "codex_path"}
        }
    inference_config.update(
        {
            "browser": {"enabled": False},
            "lsp_enabled": False,
            "lsp_auto_install": False,
            "officecli": {"enabled": False, "auto_install": False},
        }
    )
    return {
        **{
            key: value
            for key, value in params.items()
            if key
            not in {
                "enabled_tools",
                "enabled_tool_groups",
                "mcp_servers",
                "mcp_credential_revisions",
                "skill_manifests",
                "secrets",
                "web_config",
            }
        },
        "config": inference_config,
        "enabled_tools": [],
        "enabled_tool_groups": [],
        "mcp_servers": [],
        "skill_manifests": [],
        "secrets": {},
        "web_config": {},
    }
