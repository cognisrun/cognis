"""Pinned OfficeCLI compatibility manifest."""

from __future__ import annotations

import platform
from dataclasses import dataclass
from typing import Any

# Renovate updates the version and every asset digest below in one PR.
# renovate: datasource=github-release-attachments depName=iOfficeAI/OfficeCLI
OFFICECLI_CERTIFIED_VERSION = "v1.0.167"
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
        # renovate: datasource=github-release-attachments depName=iOfficeAI/OfficeCLI digestVersion=v1.0.167
        sha256="9ed340e1ca20cb4a99f6d970777d835d01b4f5860dbf48c03551b521912f2505",
        url=f"{OFFICECLI_RELEASE_BASE}/officecli-linux-x64",
    ),
    "linux-arm64": OfficeCliAsset(
        platform_key="linux-arm64",
        filename="officecli-linux-arm64",
        # renovate: datasource=github-release-attachments depName=iOfficeAI/OfficeCLI digestVersion=v1.0.167
        sha256="c90042589a2c94a03797bbacbcec79141434fec8940fa970a153d95ce19f446e",
        url=f"{OFFICECLI_RELEASE_BASE}/officecli-linux-arm64",
    ),
    "darwin-arm64": OfficeCliAsset(
        platform_key="darwin-arm64",
        filename="officecli-mac-arm64",
        # renovate: datasource=github-release-attachments depName=iOfficeAI/OfficeCLI digestVersion=v1.0.167
        sha256="1853bbdd313d5b01854ace3a92bccf460f6c9e22290567a8cc2b240242a3093e",
        url=f"{OFFICECLI_RELEASE_BASE}/officecli-mac-arm64",
    ),
    "darwin-x64": OfficeCliAsset(
        platform_key="darwin-x64",
        filename="officecli-mac-x64",
        # renovate: datasource=github-release-attachments depName=iOfficeAI/OfficeCLI digestVersion=v1.0.167
        sha256="9dcb32827d80299c6f20b82bff6db13360c303fe2e1e050be8d1c013c625bf45",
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
