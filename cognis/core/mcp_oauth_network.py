"""Controller-owned OAuth destination checks and DNS-pinned HTTP transport."""

from __future__ import annotations

import socket
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from ipaddress import IPv4Address, IPv6Address, ip_address, ip_network

import httpx

from cognis.config import controller_mcp_trusted_destinations, mcp_oauth_trusted_destinations
from cognis.core.pinned_transport import PinnedDestinationTransport


def _parse(url: str, name: str) -> tuple[httpx.URL, str, int]:
    try:
        parsed = httpx.URL(url)
    except httpx.InvalidURL as exc:
        raise ValueError(f"{name} URL is malformed") from exc
    host = parsed.raw_host.decode("ascii")
    if not host or parsed.userinfo or parsed.fragment:
        raise ValueError(f"{name} requires a host without userinfo or fragment")
    port = parsed.port if parsed.port is not None else (443 if parsed.scheme == "https" else 80)
    if not 1 <= port <= 65535:
        raise ValueError(f"{name} port is invalid")
    return parsed, host, port


def _addresses(host: str, port: int, name: str) -> list[IPv4Address | IPv6Address]:
    try:
        return [ip_address(host)]
    except ValueError:
        pass
    try:
        addresses = [
            ip_address(info[4][0])
            for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
        ]
    except OSError as exc:
        raise ValueError(f"{name} host could not be resolved") from exc
    if not addresses:
        raise ValueError(f"{name} host could not be resolved")
    return addresses


_SHARED_ADDRESS_SPACE = ip_network("100.64.0.0/10")
# Deprecated site-local addresses: not global, though Python's ``is_global`` says so.
_SITE_LOCAL = ip_network("fec0::/10")
# IPv6 ranges that carry an IPv4 address in their last 32 bits (RFC 6052 well-known
# NAT64 prefix, deprecated IPv4-compatible addresses, SIIT IPv4-translated addresses).
_IPV4_IN_LAST_32_BITS = (
    ip_network("64:ff9b::/96"),
    ip_network("::/96"),
    ip_network("::ffff:0:0:0/96"),
)
# Local-use NAT64 (RFC 8215): where the IPv4 address sits depends on the operator's
# prefix length, so nothing inside it counts as public.
_LOCAL_NAT64 = ip_network("64:ff9b:1::/48")

# Set while the OAuth requests of a controller-hosted MCP server run: they follow the
# same public-address rule as the server's own requests (``controller_hosted_oauth``).
_controller_hosted: ContextVar[bool] = ContextVar("controller_hosted_oauth", default=False)


@contextmanager
def controller_hosted_oauth(enabled: bool = True) -> Iterator[None]:
    """Check every OAuth destination inside the block like a controller-hosted MCP request."""
    token = _controller_hosted.set(enabled or _controller_hosted.get())
    try:
        yield
    finally:
        _controller_hosted.reset(token)


def _embedded_ipv4(address: IPv6Address) -> IPv4Address | None:
    if address.ipv4_mapped is not None:
        return address.ipv4_mapped
    if address.sixtofour is not None:
        return address.sixtofour
    if address.teredo is not None:
        return address.teredo[1]
    if any(address in network for network in _IPV4_IN_LAST_32_BITS):
        return IPv4Address(int(address) & 0xFFFFFFFF)
    return None


def is_public_address(address: IPv4Address | IPv6Address) -> bool:
    """Whether ``address`` reaches the public internet and nothing of the instance's own.

    ``is_global`` alone lets through IPv6 forms that carry a private IPv4 address
    (NAT64, IPv4-compatible, 6to4, Teredo) and deprecated site-local addresses.
    """
    if not address.is_global or address.is_multicast:
        return False
    if isinstance(address, IPv4Address):
        return True
    if address in _SITE_LOCAL or address in _LOCAL_NAT64:
        return False
    embedded = _embedded_ipv4(address)
    return embedded is None or (embedded.is_global and not embedded.is_multicast)


def resolve_oauth_destination(url: str, *, allow_http_localhost: bool = True) -> str:
    """Validate an OAuth URL and return one checked numeric destination.

    Inside ``controller_hosted_oauth`` the controller-hosted MCP rule applies instead
    (``resolve_controller_mcp_destination``): https and public addresses only.
    """
    if _controller_hosted.get():
        return _resolve_public(url, "OAuth endpoint")
    parsed, host, port = _parse(url, "OAuth endpoint")
    localhost = host in {"localhost", "127.0.0.1", "::1"}
    if parsed.scheme != "https" and not (
        parsed.scheme == "http" and allow_http_localhost and localhost
    ):
        raise ValueError("OAuth endpoints must use https except localhost development URLs")
    trusted = mcp_oauth_trusted_destinations().get((host, port), ())
    addresses = _addresses(host, port, "OAuth endpoint")
    for candidate in addresses:
        if trusted:
            if parsed.scheme != "https" or not any(
                candidate in ip_network(cidr) for cidr in trusted
            ):
                raise ValueError("OAuth endpoint destination is outside its trusted CIDRs")
        elif candidate.is_loopback:
            if not localhost:
                raise ValueError("OAuth endpoints cannot target loopback aliases")
        elif (
            candidate.is_private
            or candidate in _SHARED_ADDRESS_SPACE
            or candidate.is_link_local
            or candidate.is_reserved
            or candidate.is_multicast
            or candidate.is_unspecified
        ):
            raise ValueError("OAuth endpoints cannot target private or link-local addresses")
    return str(addresses[0])


def resolve_controller_mcp_destination(url: str) -> str:
    """Check one request of a controller-hosted MCP server; return the address to connect to.

    https only, and every resolved address must be public (``is_public_address``: no
    loopback, private, shared, link-local or metadata range, also not inside an IPv6
    form that carries one). The only exceptions are the operator's exact ``host:port``
    entries in ``COGNIS_CONTROLLER_MCP_TRUSTED_DESTINATIONS``; the OAuth development
    exceptions (localhost) do not apply here, nor to the server's OAuth requests.
    """
    return _resolve_public(url, "MCP server")


def _resolve_public(url: str, name: str) -> str:
    parsed, host, port = _parse(url, name)
    if parsed.scheme != "https":
        raise ValueError(f"A controller-hosted {name} must use https")
    trusted = controller_mcp_trusted_destinations().get((host, port), ())
    addresses = _addresses(host, port, name)
    for candidate in addresses:
        if trusted:
            if not any(candidate in ip_network(cidr) for cidr in trusted):
                raise ValueError(f"{name} destination is outside its trusted CIDRs")
        elif not is_public_address(candidate):
            raise ValueError(f"A controller-hosted {name} must be at a public address")
    return str(addresses[0])


class OAuthDestinationTransport(PinnedDestinationTransport):
    """Pin every OAuth HTTP request while retaining its TLS and HTTP authority."""

    def __init__(self) -> None:
        super().__init__(
            lambda url: (resolve_oauth_destination(str(url)),), endpoint_name="OAuth endpoint"
        )
