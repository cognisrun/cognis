"""Requests over reused connections against a real Uvicorn server."""

from __future__ import annotations

import asyncio
import contextlib
import time
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
import uvicorn

from cognis.cli import serve as serve_module
from cognis.core.worker_offload import WorkerOffload
from cognis.http_keepalive import service_limits
from cognis.providers.guardrails.intaris import IntarisProvider
from cognis.providers.memory.mnemory import MnemoryProvider


@contextlib.asynccontextmanager
async def _served(app: Any, **config: Any) -> AsyncIterator[str]:
    server = uvicorn.Server(
        uvicorn.Config(app, port=0, log_config=None, access_log=False, lifespan="off", **config)
    )
    task = asyncio.create_task(server.serve())
    try:
        while not server.started:
            await asyncio.sleep(0.01)
        port = server.servers[0].sockets[0].getsockname()[1]
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await task


async def _ok(scope: Any, receive: Any, send: Any) -> None:
    while (await receive()).get("more_body"):
        pass
    await send(
        {"type": "http.response.start", "status": 200, "headers": [(b"content-length", b"2")]}
    )
    await send({"type": "http.response.body", "body": b"ok"})


@pytest.mark.asyncio
@pytest.mark.parametrize("limits", ["equal", "service"])
async def test_a_busy_client_never_writes_to_a_connection_the_server_closes(limits: str) -> None:
    """The production failure: the loop stalls between taking a connection and writing to it."""

    async def stall(name: str, _info: Any) -> None:
        if name == "http11.send_request_headers.started":
            time.sleep(0.4)  # noqa: ASYNC251 - the stall is what is tested

    # One server second stands for the five of a companion service.
    pool = httpx.Limits(keepalive_expiry=1.0) if limits == "equal" else service_limits()
    if limits == "service":
        pool.keepalive_expiry = pool.keepalive_expiry / 5
    async with (
        _served(_ok, timeout_keep_alive=1) as url,
        httpx.AsyncClient(limits=pool, trust_env=False) as client,
    ):
        await client.post(url, content=b"x")
        await asyncio.sleep(0.8)
        again = client.post(url, content=b"x", extensions={"trace": stall})
        if limits == "equal":
            with pytest.raises((httpx.ReadError, httpx.WriteError, httpx.RemoteProtocolError)):
                await again
        else:
            assert (await again).status_code == 200


def test_the_controller_outlives_the_idle_connections_of_default_clients(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configs: list[uvicorn.Config] = []
    monkeypatch.setattr(
        serve_module, "load_config", lambda: SimpleNamespace(host="127.0.0.1", port=0)
    )
    monkeypatch.setattr(serve_module, "create_app", lambda **_: _ok)
    monkeypatch.setattr(serve_module, "run_server", lambda config, _: configs.append(config))
    serve_module.serve()
    # httpx reuses idle connections for 5 s unless told otherwise.
    assert configs[0].timeout_keep_alive >= 60


@pytest.mark.asyncio
async def test_service_clients_drop_idle_connections_before_the_services_do() -> None:
    offload = WorkerOffload(SimpleNamespace(), SimpleNamespace(), "api-1")  # type: ignore[arg-type]
    clients = [
        offload._client,  # noqa: SLF001
        IntarisProvider("http://intaris.test", SimpleNamespace()).client,
        MnemoryProvider("http://mnemory.test", SimpleNamespace()).client,
    ]
    for client in clients:
        # Uvicorn's default, which Intaris and Mnemory use, is 5 s.
        assert client._transport._pool._keepalive_expiry <= 3  # noqa: SLF001
        await client.aclose()
