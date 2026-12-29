"""Idle-connection lifetimes of HTTP between Cognis services.

A client that reuses an idle connection while the server closes it loses the request
without knowing whether it ran. The client must therefore give up idle connections well
before the server does, with room for a busy event loop between choosing a connection
and writing to it.
"""

from __future__ import annotations

import httpx

# How long the controller keeps an idle connection; above httpx's 5 s default, which
# clients outside this repository use, and the usual 60 s of a reverse proxy.
SERVER_KEEPALIVE_SECONDS = 75
# How long our clients reuse an idle connection to another Cognis service. Intaris and
# Mnemory close theirs after Uvicorn's default of 5 s.
CLIENT_KEEPALIVE_SECONDS = 2.0


def service_limits(
    *, max_connections: int = 100, max_keepalive_connections: int = 20
) -> httpx.Limits:
    """Connection limits for a pooled client of another Cognis service."""
    return httpx.Limits(
        max_connections=max_connections,
        max_keepalive_connections=max_keepalive_connections,
        keepalive_expiry=CLIENT_KEEPALIVE_SECONDS,
    )
