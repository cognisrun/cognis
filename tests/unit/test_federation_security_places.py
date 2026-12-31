"""Security review: connections that a cancelled request leaves behind."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Coroutine, Generator
from pathlib import Path
from typing import Any

import httpx

from cognis.core.pinned_transport import PinnedDestinationTransport
from tests.unit.test_federation_transport import Authority, Dns, answer, dns, serve  # noqa: F401

PLACES = 4


class CancelledAt:
    """Runs a coroutine, and cancels its task while that waits for the n-th time."""

    def __init__(self, work: Coroutine[Any, Any, None], point: int) -> None:
        self._work = work
        self._point = point
        self.waits = 0

    def __await__(self) -> Generator[Any, Any, None]:
        task = asyncio.current_task()
        assert task is not None
        steps = self._work.__await__()
        step: Any = steps.send
        value: Any = None
        while True:
            try:
                waiting = step(value)
            except StopIteration:
                return
            self.waits += 1
            if self.waits == self._point:
                asyncio.get_running_loop().call_soon(task.cancel)
            try:
                value = yield waiting
                step = steps.send
            except BaseException as exc:
                step, value = steps.throw, exc


async def _run(work: CancelledAt) -> None:
    await work


async def test_no_cancelled_request_takes_the_place_of_later_ones(
    tmp_path: Path,
    dns: Dns,  # noqa: F811
) -> None:
    """A total timeout can end a request at any point, also between its handshake and its headers.

    The server is honest. Once every place is lost, it cannot be reached until a restart.
    """
    authority = Authority(tmp_path)
    lost = []
    async with serve(authority, dns, answer()) as server:
        for point in range(1, 100):
            transport = PinnedDestinationTransport(
                lambda url: ("127.0.0.1",),
                endpoint_name="Test",
                ssl_context=authority.client_context(),
                limits=httpx.Limits(max_connections=PLACES, max_keepalive_connections=2),
            )
            async with httpx.AsyncClient(transport=transport) as client:

                async def ask(client: httpx.AsyncClient = client) -> None:
                    await client.get(server.origin)

                for _ in range(PLACES):
                    asking = CancelledAt(ask(), point)
                    with contextlib.suppress(asyncio.CancelledError):
                        await asyncio.create_task(_run(asking))
                try:
                    # As many at once as there are places.
                    async with asyncio.TaskGroup() as group:
                        for _ in range(PLACES):
                            group.create_task(client.get(server.origin, timeout=2))
                except* httpx.PoolTimeout:
                    lost.append(point)
            if asking.waits < point:
                break
    assert lost == []
