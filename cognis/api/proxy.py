"""Trusted reverse-proxy request metadata."""

from __future__ import annotations

import ipaddress
from typing import Any


def trusted_client_ip(connection: Any) -> str:
    """Return the address of the client, as far as the configured proxies vouch for it.

    Without a trusted proxy that is the direct peer. Behind trusted proxies it is the
    last forwarded address that is not one of them; everything to its left is the
    client's own claim. A proxy may add its entry as a separate header line, so all
    lines count, in order.
    """
    client_host = connection.client.host if connection.client is not None else "unknown"
    try:
        peer_ip = ipaddress.ip_address(client_host)
    except ValueError:
        return str(client_host)
    config = getattr(connection.app.state, "config", None)
    trusted_cidrs = getattr(config, "trusted_proxy_cidrs", ())
    trusted_networks = tuple(ipaddress.ip_network(cidr, strict=False) for cidr in trusted_cidrs)
    if not any(peer_ip in network for network in trusted_networks):
        return str(peer_ip)
    # From the right: each proxy vouches for the entry it appended, and an entry of the
    # client itself must not decide whether the ones after it count.
    address = peer_ip
    for value in reversed(",".join(connection.headers.getlist("x-forwarded-for")).split(",")):
        if not value.strip():
            continue
        try:
            address = ipaddress.ip_address(value.strip())
        except ValueError:
            break
        if not any(address in network for network in trusted_networks):
            break
    return str(address)


def trusted_request_scheme(connection: Any) -> str:
    """Return the direct scheme unless the immediate peer is a trusted proxy."""

    url_scheme = str(connection.url.scheme).lower()
    scheme = "https" if url_scheme == "wss" else "http" if url_scheme == "ws" else url_scheme
    client_host = connection.client.host if connection.client is not None else ""
    try:
        peer_ip = ipaddress.ip_address(client_host)
    except ValueError:
        return scheme
    trusted_cidrs = getattr(connection.app.state.config, "trusted_proxy_cidrs", ())
    trusted_networks = tuple(ipaddress.ip_network(cidr, strict=False) for cidr in trusted_cidrs)
    if not any(peer_ip in network for network in trusted_networks):
        return scheme
    forwarded = connection.headers.get("x-forwarded-proto", "").split(",", 1)[0].strip().lower()
    return forwarded if forwarded in {"http", "https"} else scheme
