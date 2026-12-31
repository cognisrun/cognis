"""Two instances for browser tests of the sign-in with the home instance.

    uv run python -m tests.e2e.home_login_server

``a`` and ``k`` are complete applications with their web app (build it first, ``npm run build``
in ``ui/``). Everything is synthetic, temporary and bound to the loopback address; guardrails,
memory and models are off.

The sign-in needs the real addresses of both, so the browser uses the proxy that runs here. It
connects every host to the loopback address. The control port (COGNIS_HOME_LOGIN_PORT, default
8292) answers ``GET /state`` with the addresses and ``POST /do/{name}`` for what administrators
do meanwhile.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import tempfile
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from fastapi import FastAPI, HTTPException

from tests.unit.home_login_env import PASSWORD, Homes, two_homes
from tests.unit.test_federation_transport import Authority


async def _copy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    with contextlib.suppress(ConnectionError):
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    writer.close()


async def _connect(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """Serve one CONNECT request of a browser."""
    with contextlib.suppress(ConnectionError, asyncio.IncompleteReadError):
        method, target, _ = (await reader.readuntil(b"\r\n\r\n")).split(b" ", 2)
        host, _, port = target.decode("ascii").rpartition(":")
        if method == b"CONNECT" and host.endswith(".example.org"):
            answers, requests = await asyncio.open_connection("127.0.0.1", int(port))
            writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            await asyncio.gather(_copy(reader, requests), _copy(answers, writer))
            return
        writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
        await writer.drain()
    writer.close()


async def _serve(homes: Homes) -> None:
    a, k = homes.a, homes.k
    await a.manage("trust", origin=k.origin)
    proxy = await asyncio.start_server(_connect, "127.0.0.1", 0)
    state: dict[str, Any] = {
        "a": a.origin,
        "k": k.origin,
        "handle": homes.handle("karel"),
        "password": PASSWORD,
        "proxy": f"http://127.0.0.1:{proxy.sockets[0].getsockname()[1]}",
    }
    steps: dict[str, Callable[[], Awaitable[Any]]] = {
        "trust": lambda: a.manage("trust", origin=k.origin),
        "untrust": lambda: a.manage("untrust", origin=k.origin),
        "block": lambda: a.manage("block", origin=k.origin),
        "unblock": lambda: a.manage("unblock", origin=k.origin),
    }
    control = FastAPI()

    @control.get("/state")
    async def read_state() -> dict[str, Any]:
        return state

    @control.post("/do/{name}")
    async def step(name: str) -> dict[str, Any]:
        if name not in steps:
            raise HTTPException(404)
        await steps[name]()
        return state

    port = int(os.environ.get("COGNIS_HOME_LOGIN_PORT", "8292"))
    await uvicorn.Server(
        uvicorn.Config(control, host="127.0.0.1", port=port, log_level="warning")
    ).serve()
    proxy.close()


async def main() -> None:
    """Run until the process is stopped."""
    environment = pytest.MonkeyPatch()
    environment.setenv("COGNIS_DEFAULT_GUARDRAILS_BACKEND", "none")
    environment.setenv("COGNIS_DEFAULT_MEMORY_BACKEND", "none")
    with tempfile.TemporaryDirectory(prefix="cognis-home-login-") as directory:
        path = Path(directory)
        async with two_homes("sqlite", path, environment, Authority(path)) as homes:
            await _serve(homes)


if __name__ == "__main__":
    asyncio.run(main())
