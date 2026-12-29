"""The servers a vault connection can point at, and the endpoints each one resolves to.

Cloud endpoints come from the Bitwarden clients' own production region table (the bundled
Bitwarden CLI 2026.11.2 that the contract test uses as its oracle carries it): every service
has its own host and its requests carry no service prefix. A self-hosted server (Vaultwarden)
serves the same services under ``/identity``, ``/api`` and ``/events`` of one base URL.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from cognis.providers.credentials.vaultwarden import VaultwardenEndpoints, validated_base_url


@dataclass(frozen=True)
class VaultwardenServer:
    """One selectable server. ``verified`` is true only for what the contract test exercises."""

    id: str
    label: str
    verified: bool
    requires_base_url: bool


SERVER_CATALOG: Final[tuple[VaultwardenServer, ...]] = (
    VaultwardenServer("bitwarden_us", "Bitwarden (US cloud)", False, False),
    VaultwardenServer("bitwarden_eu", "Bitwarden (EU cloud)", False, False),
    VaultwardenServer("custom", "Vaultwarden / self-hosted", True, True),
)
SERVER_IDS: Final = tuple(server.id for server in SERVER_CATALOG)

_CLOUD_REGION_DOMAINS: Final = {"bitwarden_us": "bitwarden.com", "bitwarden_eu": "bitwarden.eu"}


def endpoints_for(server: str, base_url: str | None) -> VaultwardenEndpoints:
    """The endpoints of ``server``; ``base_url`` is required for ``custom`` and ignored otherwise."""

    domain = _CLOUD_REGION_DOMAINS.get(server)
    if domain is not None:
        return VaultwardenEndpoints(
            identity=f"https://identity.{domain}",
            api=f"https://api.{domain}",
            events=f"https://events.{domain}",
        )
    if server != "custom" or base_url is None:
        raise ValueError("Unknown server, or a custom server without a base URL")
    base, _origin = validated_base_url(base_url)
    return VaultwardenEndpoints(
        identity=f"{base}/identity", api=f"{base}/api", events=f"{base}/events"
    )
