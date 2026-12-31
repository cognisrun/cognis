"""Which network addresses a call to another instance may reach (spec section 6.4)."""

from __future__ import annotations

import socket
from collections.abc import Mapping
from ipaddress import (
    IPv4Address,
    IPv4Network,
    IPv6Address,
    IPv6Network,
    ip_address,
    ip_network,
)

from cognis.core.federation.identity import (
    InstanceOrigin,
    InvalidIdentityError,
    canonicalize_host,
    canonicalize_origin,
    origin_host,
)

# Private networks an operator allows, by the canonical host that may use them.
PrivateDestinations = Mapping[str, tuple[IPv4Network | IPv6Network, ...]]

# Refused even when an operator allows a network that contains them.
_FORBIDDEN: tuple[IPv4Network | IPv6Network, ...] = (
    IPv4Network("0.0.0.0/32"),
    IPv6Network("::/128"),
    IPv4Network("224.0.0.0/4"),
    IPv6Network("ff00::/8"),
    # Link-local, including the usual 169.254.169.254 metadata address.
    IPv4Network("169.254.0.0/16"),
    IPv6Network("fe80::/10"),
    # Cloud metadata outside the link-local ranges.
    IPv4Network("100.100.100.200/32"),  # Alibaba Cloud
    IPv4Network("168.63.129.16/32"),  # Azure; ``is_global`` is true for it
    IPv4Network("192.0.0.192/32"),  # Oracle Cloud
    IPv6Network("fd00:ec2::/32"),  # AWS
    IPv6Network("fd20:ce::254/128"),  # Google Cloud
    IPv6Network("fd00:42::42/128"),  # Scaleway
)

_NAT64 = IPv6Network("64:ff9b::/96")
_GLOBAL_UNICAST_V6 = IPv6Network("2000::/3")
# ``is_global`` depends on the Python patch release for these, or is true although
# no instance can live there: protocol assignments, documentation, 6to4 relays.
_NOT_PUBLIC: tuple[IPv4Network | IPv6Network, ...] = (
    IPv4Network("192.0.0.0/24"),
    IPv4Network("192.88.99.0/24"),
    IPv6Network("2001::/23"),
    IPv6Network("2001:db8::/32"),
    IPv6Network("3fff::/20"),
)


def parse_private_destinations(raw: str) -> dict[str, tuple[IPv4Network | IPv6Network, ...]]:
    """Parse comma-separated ``host=CIDR`` entries, or raise ``ValueError``."""
    destinations: dict[str, tuple[IPv4Network | IPv6Network, ...]] = {}
    for entry in filter(None, (part.strip() for part in raw.split(","))):
        host, separator, cidr = entry.partition("=")
        try:
            if not separator or "/" not in cidr:
                raise ValueError("expected host=CIDR")
            host = canonicalize_host(host)
            network = ip_network(cidr, strict=True)
            if network.is_global:
                raise ValueError("the network is not private")
            if any(_within(network, forbidden) for forbidden in _FORBIDDEN):
                raise ValueError("this network is never allowed")
        except ValueError as exc:
            raise ValueError(f"entry {entry!r}: {exc}") from exc
        destinations[host] = (*destinations.get(host, ()), network)
    return destinations


def usable_federation_origin(
    public_base_url: str, private_destinations: PrivateDestinations
) -> InstanceOrigin | None:
    """Return this instance's origin, or None when its public URL cannot federate.

    Nobody else reaches a local name or a non-public address, so such a host
    qualifies only when the operator lists it as a private destination.
    """
    try:
        origin = canonicalize_origin(public_base_url)
    except InvalidIdentityError:
        return None
    host = origin_host(origin)
    if host in private_destinations or not _is_local_host(host):
        return origin
    return None


def _is_local_host(host: str) -> bool:
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        address = ip_address(host.strip("[]"))
    except ValueError:
        return False
    return not _may_connect(address, ())


def resolve_checked_addresses(
    host: str, port: int, private_destinations: PrivateDestinations
) -> tuple[str, ...]:
    """Resolve a canonical host and return its addresses, all of them checked.

    One refused address refuses the host: a mixed answer is how DNS rebinding
    smuggles an internal target past a check. Blocking; raises ``ValueError``.
    """
    try:
        answers = socket.getaddrinfo(host.strip("[]"), port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as exc:
        raise ValueError("The instance host could not be resolved") from exc
    addresses = list(dict.fromkeys(ip_address(str(answer[4][0])) for answer in answers))
    allowed = private_destinations.get(host, ())
    if not addresses or not all(_may_connect(address, allowed) for address in addresses):
        raise ValueError("The instance host resolves to a refused address")
    return tuple(str(address) for address in addresses)


def _may_connect(
    address: IPv4Address | IPv6Address, allowed: tuple[IPv4Network | IPv6Network, ...]
) -> bool:
    target = _actual_target(address)
    if any(target in network for network in _FORBIDDEN):
        return False
    return any(target in network for network in allowed) or _is_public(target)


def _actual_target(address: IPv4Address | IPv6Address) -> IPv4Address | IPv6Address:
    """Return the IPv4 address that an IPv6 transition address leads to."""
    if isinstance(address, IPv4Address):
        return address
    if address in _NAT64:
        return IPv4Address(int(address) & 0xFFFFFFFF)
    return address.ipv4_mapped or address.sixtofour or address


def _is_public(address: IPv4Address | IPv6Address) -> bool:
    if not address.is_global or any(address in network for network in _NOT_PUBLIC):
        return False
    return isinstance(address, IPv4Address) or address in _GLOBAL_UNICAST_V6


def _within(network: IPv4Network | IPv6Network, parent: IPv4Network | IPv6Network) -> bool:
    if isinstance(network, IPv4Network):
        return isinstance(parent, IPv4Network) and network.subnet_of(parent)
    return isinstance(parent, IPv6Network) and network.subnet_of(parent)
