"""Pinned OfficeCLI compatibility manifest."""

from __future__ import annotations

import platform
from dataclasses import dataclass
from typing import Any

# Renovate updates the version and every asset digest below in one PR.
# renovate: datasource=github-release-attachments depName=iOfficeAI/OfficeCLI
OFFICECLI_CERTIFIED_VERSION = "v1.0.169"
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
        # renovate: datasource=github-release-attachments depName=iOfficeAI/OfficeCLI digestVersion=v1.0.169
        sha256="e3649bbb9123e59fe5cb570374a7a4c5b97b0f268ad61f78f2aa8fc9c13e7435",
        url=f"{OFFICECLI_RELEASE_BASE}/officecli-linux-x64",
    ),
    "linux-arm64": OfficeCliAsset(
        platform_key="linux-arm64",
        filename="officecli-linux-arm64",
        # renovate: datasource=github-release-attachments depName=iOfficeAI/OfficeCLI digestVersion=v1.0.169
        sha256="aa09a82969c5ca671cfeff59d524b60d15c5476b6cf701c44bc1d6d964cc60f3",
        url=f"{OFFICECLI_RELEASE_BASE}/officecli-linux-arm64",
    ),
    "darwin-arm64": OfficeCliAsset(
        platform_key="darwin-arm64",
        filename="officecli-mac-arm64",
        # renovate: datasource=github-release-attachments depName=iOfficeAI/OfficeCLI digestVersion=v1.0.169
        sha256="5fe01601bef2292b47aae2e0326c5426edc1353184c82dabf22560a010edaed6",
        url=f"{OFFICECLI_RELEASE_BASE}/officecli-mac-arm64",
    ),
    "darwin-x64": OfficeCliAsset(
        platform_key="darwin-x64",
        filename="officecli-mac-x64",
        # renovate: datasource=github-release-attachments depName=iOfficeAI/OfficeCLI digestVersion=v1.0.169
        sha256="3a1220b79321cd9b77205ba81023982ec2f0b1a0ebffb9b97df959d27f8e24cc",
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
