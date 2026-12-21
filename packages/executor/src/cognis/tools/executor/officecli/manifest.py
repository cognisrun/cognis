"""Pinned OfficeCLI compatibility manifest."""

from __future__ import annotations

import platform
from dataclasses import dataclass
from typing import Any

# Renovate updates the version and every asset digest below in one PR.
# renovate: datasource=github-release-attachments depName=iOfficeAI/OfficeCLI
OFFICECLI_CERTIFIED_VERSION = "v1.0.165"
OFFICECLI_RELEASE_BASE = (
    "https://github.com/iOfficeAI/OfficeCLI/releases/download/" + OFFICECLI_CERTIFIED_VERSION
)


@dataclass(frozen=True)
class OfficeCliAsset:
    platform_key: str
    filename: str
    sha256: str
    url: str


OFFICECLI_ASSETS: dict[str, OfficeCliAsset] = {
    "linux-x64": OfficeCliAsset(
        platform_key="linux-x64",
        filename="officecli-linux-x64",
        # renovate: datasource=github-release-attachments depName=iOfficeAI/OfficeCLI digestVersion=v1.0.165
        sha256="cd86f8811322388cbc3790f720aa712271182b467b94b21cc4e32b7d124e9396",
        url=f"{OFFICECLI_RELEASE_BASE}/officecli-linux-x64",
    ),
    "linux-arm64": OfficeCliAsset(
        platform_key="linux-arm64",
        filename="officecli-linux-arm64",
        # renovate: datasource=github-release-attachments depName=iOfficeAI/OfficeCLI digestVersion=v1.0.165
        sha256="c70f153ade9e0a141b5054f6aa9b98b26d2066de121c35da9541cf25f5d30c48",
        url=f"{OFFICECLI_RELEASE_BASE}/officecli-linux-arm64",
    ),
    "darwin-arm64": OfficeCliAsset(
        platform_key="darwin-arm64",
        filename="officecli-mac-arm64",
        # renovate: datasource=github-release-attachments depName=iOfficeAI/OfficeCLI digestVersion=v1.0.165
        sha256="060994f5833462a78753145f2b882b30edb5a96c7536ef68a5a3b5deada7d393",
        url=f"{OFFICECLI_RELEASE_BASE}/officecli-mac-arm64",
    ),
    "darwin-x64": OfficeCliAsset(
        platform_key="darwin-x64",
        filename="officecli-mac-x64",
        # renovate: datasource=github-release-attachments depName=iOfficeAI/OfficeCLI digestVersion=v1.0.165
        sha256="1cd125de6270b437439a96ecf1ebab9fa3717171ef46f5288c6080b98ec60de4",
        url=f"{OFFICECLI_RELEASE_BASE}/officecli-mac-x64",
    ),
}

OFFICECLI_CERTIFIED_CAPABILITIES: dict[str, Any] = {
    "version": OFFICECLI_CERTIFIED_VERSION,
    "formats": ["docx", "xlsx", "pptx"],
    "tools": [
        "office_read",
        "office_get",
        "office_query",
        "office_validate",
        "office_render",
        "office_create",
        "office_patch",
    ],
    "read_views": ["outline", "stats", "issues", "text", "annotated", "html", "json"],
    "render_views": ["html", "screenshot", "svg", "pdf", "forms"],
    "verbs": ["create", "view", "get", "query", "validate", "add", "set", "remove"],
}


def normalize_platform(system: str | None = None, machine: str | None = None) -> str | None:
    os_name = (system or platform.system()).lower()
    arch = (machine or platform.machine()).lower()
    if arch in {"x86_64", "amd64"}:
        arch_key = "x64"
    elif arch in {"aarch64", "arm64"}:
        arch_key = "arm64"
    else:
        return None
    if os_name == "linux":
        return f"linux-{arch_key}"
    if os_name == "darwin":
        return f"darwin-{arch_key}"
    return None


def certified_asset_for_platform(platform_key: str | None = None) -> OfficeCliAsset | None:
    return OFFICECLI_ASSETS.get(platform_key or normalize_platform() or "")


def certified_capabilities_for_version(version: str | None) -> dict[str, Any] | None:
    if version == OFFICECLI_CERTIFIED_VERSION:
        return dict(OFFICECLI_CERTIFIED_CAPABILITIES)
    return None


def certified_tool_names(version: str | None = OFFICECLI_CERTIFIED_VERSION) -> set[str]:
    capabilities = certified_capabilities_for_version(version)
    if not capabilities:
        return set()
    return set(capabilities["tools"])
