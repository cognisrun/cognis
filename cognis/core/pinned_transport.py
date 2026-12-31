"""HTTP transport that connects only to addresses its destination policy has checked."""

from __future__ import annotations

import asyncio
import math
import ssl
import sys
import time
from collections import OrderedDict
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Iterator, Sequence
from concurrent.futures import Executor
from contextlib import contextmanager
from functools import partial
from typing import Any

import anyio
import httpcore
import httpx
from anyio.streams.tls import TLSAttribute, TLSStream

# Blocking policy hook: resolve a URL's host, refuse the destination with
# ``ValueError``, or return the checked numeric addresses in order of preference.
DestinationPolicy = Callable[[httpx.URL], Sequence[str]]

_MAX_ADDRESSES_TRIED = 4
_DEFAULT_LIMITS = httpx.Limits(max_connections=100, max_keepalive_connections=20)

# What a server may send that is no content: responses that announce the real one, status line and
# headers, and later the sizes and extensions of chunks and the trailers. As much as clients on
# Node.js take, and four times what a proxy such as nginx passes on by default.
_MAX_OVERHEAD_BYTES = 16 * 1024
# Each byte of content makes room for so many others. A chunk with a single one has 5 to 12.
_OVERHEAD_PER_CONTENT_BYTE = 16
# The same for TLS, which keeps session tickets, new keys and empty records for itself. A long chain
# of certificates has 20 KiB, and larger signatures are on their way.
_MAX_TLS_OVERHEAD_BYTES = 64 * 1024
# A record with a single byte has 22 to 84 others.
_TLS_OVERHEAD_PER_BYTE = 128
# What a record has besides its content, with the ciphers that are usual.
_RECORD_FRAME_BYTES = 32
_RECORD_HEADER_BYTES = 5
_LARGEST_RECORD_BYTES = 18 * 1024
# So much is taken apart at once. Full of tickets, new keys or short headers, it takes 2 to 4 ms.
_PIECE_BYTES = 4 * 1024

# A step takes 5 to 25 microseconds, and more after a pause, when the processor has slowed down. All
# connections together have less than a third of the event loop, and 40 % with nothing but new keys.
_STEPS_PER_SECOND = 8000
# Half of that, so no server alone can make others wait. Files come with 300 Mbit/s.
_STEPS_PER_SECOND_OF_ONE = 4000
# An ordinary answer needs fewer and never waits. Whoever does, waits 12 ms for each other server.
_STEPS_AT_ONCE = 100
# The event loop waits for each packet, wakes up and comes back.
_STEPS_PER_PACKET = 3
# As many as the smallest ticket or some empty headers have. They take as long as a read.
_OVERHEAD_BYTES_PER_STEP = 16
# A piece with so many bytes is worth its step. One word of a model has about 150 in its event.
_SMALL_BYTES = 1024


class DestinationRefusedError(httpx.ConnectError):
    """The destination policy refused the host, so nothing was connected."""


def create_tls_context() -> ssl.SSLContext:
    """Trust the public authorities, and let no server make a handshake as slow as it likes.

    With DHE in TLS 1.2 it chooses the group. One of 10,000 bits takes seconds, in which nothing
    else in this process runs. Servers without ECDHE are older than any that is called here.
    """
    context = httpx.create_ssl_context(trust_env=False)
    ciphers = [c for c in context.get_ciphers() if not c["kea"].startswith("kx-dhe")]
    context.set_ciphers(":".join(cipher["name"] for cipher in ciphers))
    return context


class PinnedDestinationTransport(httpx.AsyncBaseTransport):
    """Check the destination of every request and connect to the checked address.

    The policy runs for each request, and the HTTP stack below sees only a numeric
    address that it returned. A new connection therefore always goes to an address
    checked for that request, and an idle connection is reused only while its
    address is still in the current answer. TLS and HTTP keep the original host
    name.

    Whoever reads the body limits its size. Everything else that a server sends is limited here,
    and a request whose answer has more of it fails with :class:`httpx.RemoteProtocolError`.
    A server that sends an answer in very many small pieces is read later, see :class:`_Meter`.
    """

    def __init__(
        self,
        policy: DestinationPolicy,
        *,
        endpoint_name: str,
        max_pools: int = 64,
        limits: httpx.Limits = _DEFAULT_LIMITS,
        ssl_context: ssl.SSLContext | None = None,
        resolver: Executor | None = None,
    ) -> None:
        """Create the transport.

        ``max_pools`` bounds idle pools; pools serving a request are never closed
        early. ``resolver`` runs the blocking policy; None uses the loop's default.
        ``ssl_context`` comes from :func:`create_tls_context`, and so does the default.
        """
        if ssl_context is not None and not (
            ssl_context.check_hostname and ssl_context.verify_mode == ssl.CERT_REQUIRED
        ):
            raise ValueError("The TLS context must verify certificates and host names")
        self._policy = policy
        self._endpoint_name = endpoint_name
        self._max_pools = max_pools
        self._limits = limits
        self._ssl_context = ssl_context
        self._resolver = resolver
        self._pools: OrderedDict[tuple[str, str, int | None], _Pool] = OrderedDict()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        """Check the destination, then send the request to a checked address."""
        timeouts = request.extensions.get("timeout", {})
        connect_timeout = timeouts.get("connect", 5.0)
        loop = asyncio.get_running_loop()
        try:
            async with asyncio.timeout(connect_timeout):
                addresses = await loop.run_in_executor(self._resolver, self._policy, request.url)
        except TimeoutError as exc:
            raise httpx.ConnectTimeout(
                f"{self._endpoint_name} DNS resolution timed out", request=request
            ) from exc
        except ValueError as exc:
            raise DestinationRefusedError(str(exc), request=request) from exc

        # Only connection failures move on to the next address: no byte of the
        # request has been sent then, so nothing can be delivered twice. All
        # attempts share one connect timeout.
        candidates = addresses[:_MAX_ADDRESSES_TRIED]
        deadline = None if connect_timeout is None else loop.time() + connect_timeout
        for left, address in zip(range(len(candidates), 0, -1), candidates, strict=True):
            attempt = timeouts
            if deadline is not None and len(candidates) > 1:
                attempt = {**timeouts, "connect": max(deadline - loop.time(), 0.0) / left}
            try:
                return await self._send(request, address, attempt)
            except (httpx.ConnectError, httpx.ConnectTimeout):
                if left == 1:
                    raise
        raise DestinationRefusedError(
            f"{self._endpoint_name} host could not be resolved", request=request
        )

    async def _send(
        self, request: httpx.Request, address: str, timeouts: dict[str, float | None]
    ) -> httpx.Response:
        headers = request.headers.copy()
        headers["Host"] = request.url.netloc.decode("ascii")
        assert isinstance(request.stream, httpx.AsyncByteStream)
        pinned = httpcore.Request(
            request.method,
            httpcore.URL(
                scheme=request.url.raw_scheme,
                host=address.encode("ascii"),
                port=request.url.port,
                target=request.url.raw_path,
            ),
            headers=headers.raw,
            content=request.stream,
            extensions={
                **request.extensions,
                "timeout": timeouts,
                "sni_hostname": request.url.raw_host.decode("ascii"),
            },
        )
        # Separate pools prevent TLS reuse between hostnames sharing an IP.
        key = (request.url.scheme, request.url.host, request.url.port)
        pool = self._pools.get(key)
        if pool is None:
            pool = self._pools[key] = _Pool(
                self._create_connections, self._limits.max_connections or sys.maxsize
            )
        self._pools.move_to_end(key)
        try:
            connections = await pool.enter(timeouts.get("pool"))
            try:
                with _httpx_errors():
                    response = await connections.handle_async_request(pinned)
            except BaseException:
                await pool.leave(connections)
                raise
        except BaseException:
            await self._close_surplus_pools()
            raise
        connection = response.extensions["network_stream"]
        # It is another one after a switch of protocols. ``h11`` refuses that, as an error of the
        # protocol, unless the request asked for it, and none here does.
        assert isinstance(connection, _MeteredStream)
        return httpx.Response(
            response.status,
            headers=response.headers,
            stream=_PooledStream(
                response, connection, partial(pool.leave, connections), self._close_surplus_pools
            ),
            extensions=response.extensions,
        )

    def _create_connections(self) -> httpcore.AsyncConnectionPool:
        # Not ``httpx.AsyncHTTPTransport``: that one takes no network backend.
        if self._ssl_context is None:
            self._ssl_context = create_tls_context()
        return httpcore.AsyncConnectionPool(
            ssl_context=self._ssl_context,
            max_connections=self._limits.max_connections,
            max_keepalive_connections=self._limits.max_keepalive_connections,
            keepalive_expiry=self._limits.keepalive_expiry,
            network_backend=_MeteredBackend(),
        )

    async def _close_surplus_pools(self) -> None:
        """Close the least recently used idle pools above the bound."""
        while len(self._pools) > self._max_pools:
            idle = next((key for key, pool in self._pools.items() if not pool.active), None)
            if idle is None:
                return
            await self._pools.pop(idle).aclose()

    async def aclose(self) -> None:
        """Close every connection pool."""
        while self._pools:
            _, pool = self._pools.popitem()
            await pool.aclose()


@contextmanager
def _httpx_errors() -> Iterator[None]:
    """Raise the errors of ``httpcore`` as those of ``httpx``, which have the same names."""
    try:
        yield
    except (
        httpcore.TimeoutException,
        httpcore.NetworkError,
        httpcore.ProtocolError,
        httpcore.UnsupportedProtocol,
    ) as exc:
        raise getattr(httpx, type(exc).__name__)(str(exc)) from exc


class _Budget:
    """The steps that all connections together may take.

    Answers are read on the event loop, which serves everybody else as well. What that costs depends
    on the number of steps and hardly on their size, so a slow line is enough to keep a processor
    busy, and a limit for each connection is none for many of them.
    """

    def __init__(self) -> None:
        self._taken_until = 0.0

    def take(self, steps: float) -> float:
        """Pay for steps, and return when all that others paid for before is over.

        A connection asks again only after that, so each one holds up the others by one batch.
        """
        turn = max(self._taken_until, time.monotonic())
        self._taken_until = turn + steps / _STEPS_PER_SECOND
        return turn


_BUDGET = _Budget()


class _Meter:
    """Counts the steps that reading from one connection takes, and makes it wait for them."""

    def __init__(self) -> None:
        self._steps = 0.0
        self._since = time.monotonic()

    def count(self, steps: float) -> None:
        """Add steps that were taken."""
        self._steps += steps

    def count_piece(self, size: int) -> None:
        """Count a piece of an answer, unless it is large enough to be worth its step."""
        self._steps += max(1 - size / _SMALL_BYTES, 0)

    async def turn(self) -> None:
        """Wait until there is time for what was done, one batch after the other."""
        while self._steps >= _STEPS_AT_ONCE:
            self._steps -= _STEPS_AT_ONCE
            ready = max(
                _BUDGET.take(_STEPS_AT_ONCE),
                self._since + _STEPS_AT_ONCE / _STEPS_PER_SECOND_OF_ONE,
            )
            await asyncio.sleep(ready - time.monotonic())
            self._since = time.monotonic()


class _MeteredBackend(httpcore.AnyIOBackend):
    """Opens connections that count what a server sends."""

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: Iterable[httpcore.SOCKET_OPTION] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        return _MeteredStream(
            await super().connect_tcp(
                host,
                port,
                timeout=timeout,
                local_address=local_address,
                socket_options=socket_options,
            )
        )


class _Layer:
    """TLS or HTTP on one connection, and what it keeps of all that it reads.

    Neither tells anybody about that, so everything is counted on both sides of it.
    """

    def __init__(self, meter: _Meter, most: int, per_byte: int) -> None:
        self._meter = meter
        self._most = self._room = most
        self._per_byte = per_byte
        # A handshake has room as well, but takes no steps for its certificates.
        self._kept = -math.inf

    def begin(self) -> None:
        """Give the next answer room of its own."""
        self._room = self._most
        self._kept = 0

    def read(self, size: int) -> None:
        """Count what it got."""
        self._room -= size
        self._kept += size

    def pass_on(self, size: int, frame: int = 0) -> None:
        """Count what came out of it, and what had to be around that."""
        self._room = min(self._room + size * (1 + self._per_byte), self._most)
        self._kept = max(self._kept - size - frame, 0)

    def settle(self) -> int:
        """Count what it kept until now as steps, and return how much more it may read."""
        if self._room <= 0:
            raise httpcore.RemoteProtocolError("The server sends too much that is no content")
        if self._kept > 0:
            self._meter.count(self._kept / _OVERHEAD_BYTES_PER_STEP)
            self._kept = 0
        return self._room


class _Network(anyio.abc.ByteStream):
    """The connection below TLS, which reads from it until there is something to pass on."""

    def __init__(self, stream: httpcore.AsyncNetworkStream, meter: _Meter) -> None:
        self.tls = _Layer(meter, _MAX_TLS_OVERHEAD_BYTES, _TLS_OVERHEAD_PER_BYTE)
        self.has_records = False
        # How long the server may send or take nothing.
        self.timeout: float | None = None
        self._stream = stream
        self._meter = meter
        self._received = bytearray()

    async def receive(self, max_bytes: int = 65536) -> bytes:
        self.tls.settle()
        await self._meter.turn()
        while not (size := self._ready(max_bytes)):
            data = await self._stream.read(max_bytes, self.timeout)
            if not data:
                if not self._received:
                    raise anyio.EndOfStream
                size = len(self._received)
                break
            self._received += data
            self._meter.count(_STEPS_PER_PACKET)
            await self._meter.turn()
        piece = bytes(self._received[:size])
        del self._received[:size]
        self.tls.read(size)
        return piece

    def _ready(self, max_bytes: int) -> int:
        """Return the size of the next piece, or 0 when more has to come first.

        TLS gets whole records, because nobody can tell yet what comes out of an unfinished one.
        """
        received = len(self._received)
        if not self.has_records:
            return min(received, max_bytes)
        size = 0
        while (begin := size + _RECORD_HEADER_BYTES) <= received:
            end = begin + int.from_bytes(self._received[begin - 2 : begin])
            if end - size > _LARGEST_RECORD_BYTES:
                # TLS refuses it, or whatever this is instead of TLS.
                return received
            if end > received or (size and end > _PIECE_BYTES):
                break
            size = end
        return size

    async def send(self, item: bytes) -> None:
        await self._stream.write(item, self.timeout)

    async def send_eof(self) -> None:
        raise NotImplementedError("HTTP closes a connection as a whole")

    async def aclose(self) -> None:
        await self._stream.aclose()


# Nothing of a request was sent then, whatever it was.
_BROKEN_HANDSHAKE = (
    anyio.BrokenResourceError,
    anyio.EndOfStream,
    ssl.SSLError,
    httpcore.NetworkError,
    httpcore.ProtocolError,
)


class _MeteredStream(httpcore.AsyncNetworkStream):
    """A connection on which a server has little room for anything but content.

    ``httpcore`` skips every response that announces another one, drops extensions of chunks and
    trailers, and says nothing about it. So all bytes are counted here, where they are read, and
    whoever gets the content makes room again.
    """

    def __init__(self, stream: httpcore.AsyncNetworkStream) -> None:
        self.meter = _Meter()
        self._connection = stream
        self._network = _Network(stream, self.meter)
        self._stream: anyio.abc.ByteStream = self._network
        self._http = _Layer(self.meter, _MAX_OVERHEAD_BYTES, _OVERHEAD_PER_CONTENT_BYTE)
        self._has_content = False

    def count_content(self, size: int) -> None:
        """Say that so many of the bytes that were read are content."""
        self._has_content = True
        self._http.pass_on(size)
        self.meter.count_piece(size)

    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        room = self._http.settle()
        await self.meter.turn()
        # Content is worth large pieces, and before it there is nothing but overhead.
        most = min(max_bytes if self._has_content else _PIECE_BYTES, room)
        # A timer for each read would cost more than the read, when TLS has the data already.
        self._network.timeout = timeout
        try:
            data = await self._stream.receive(most)
        except anyio.EndOfStream:
            return b""
        except (anyio.BrokenResourceError, ssl.SSLError) as exc:
            raise httpcore.ReadError(str(exc)) from exc
        self.meter.count(1)
        self.meter.count_piece(len(data))
        self._network.tls.pass_on(len(data), _RECORD_FRAME_BYTES)
        self._http.read(len(data))
        return data

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        # Part of a request, so what is read next is another answer.
        self._has_content = False
        self._http.begin()
        self._network.tls.begin()
        if not buffer:
            return
        self._network.timeout = timeout
        try:
            await self._stream.send(buffer)
        except (anyio.BrokenResourceError, ssl.SSLError) as exc:
            raise httpcore.WriteError(str(exc)) from exc

    async def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore.AsyncNetworkStream:
        # Not that of ``httpcore``, which shows nobody what TLS reads.
        self._network.has_records = True
        try:
            with anyio.fail_after(timeout):
                self._stream = await TLSStream.wrap(
                    self._network,
                    server_side=False,
                    hostname=server_hostname,
                    ssl_context=ssl_context,
                    standard_compatible=False,
                )
        except BaseException as exc:
            await self.aclose()
            if isinstance(exc, TimeoutError):
                raise httpcore.ConnectTimeout(str(exc)) from exc
            if isinstance(exc, _BROKEN_HANDSHAKE):
                raise httpcore.ConnectError(str(exc)) from exc
            raise
        return self

    async def aclose(self) -> None:
        await self._connection.aclose()

    def get_extra_info(self, info: str) -> Any:
        if info == "ssl_object":
            return self._stream.extra(TLSAttribute.ssl_object, None)
        return self._connection.get_extra_info(info)


class _Pool:
    """One host's connections, and the requests that use them or wait for one.

    They wait here and never in ``httpcore``. When a request there is cancelled while it waits for
    a lock, its connection stays busy for ever and keeps its place. Once all places are lost, the
    host cannot be reached any more. So connections with a lost one get no more requests, and are
    closed after their last one.
    """

    __slots__ = ("_create", "_current", "_places", "_requests", "active")

    def __init__(self, create: Callable[[], httpcore.AsyncConnectionPool], places: int) -> None:
        self.active = 0
        self._create = create
        self._places = asyncio.Semaphore(places)
        self._current = create()
        # How many requests use the current connections, and earlier ones that are not closed yet.
        self._requests = {self._current: 0}

    async def enter(self, timeout: float | None) -> httpcore.AsyncConnectionPool:
        """Wait for a place. Raises :class:`httpx.PoolTimeout`."""
        self.active += 1
        try:
            async with asyncio.timeout(timeout):
                await self._places.acquire()
        except BaseException as exc:
            self.active -= 1
            if isinstance(exc, TimeoutError):
                raise httpx.PoolTimeout(str(exc)) from exc
            raise
        self._requests[self._current] += 1
        return self._current

    async def leave(self, connections: httpcore.AsyncConnectionPool) -> None:
        """Give the place back that :meth:`enter` gave with ``connections``."""
        self.active -= 1
        self._places.release()
        self._requests[connections] -= 1
        requests = self._requests[connections]
        if connections is self._current:
            busy = sum(not (c.is_idle() or c.is_closed()) for c in connections.connections)
            if busy <= requests:
                return
            self._current = self._create()
            self._requests[self._current] = 0
        if not requests:
            del self._requests[connections]
            await connections.aclose()

    async def aclose(self) -> None:
        """Close all connections."""
        for connections in list(self._requests):
            await connections.aclose()


class _PooledStream(httpx.AsyncByteStream):
    """Response body that marks its pool idle once it is closed."""

    def __init__(
        self,
        response: httpcore.Response,
        connection: _MeteredStream,
        leave: Callable[[], Awaitable[None]],
        on_idle: Callable[[], Awaitable[None]],
    ) -> None:
        self._response = response
        self._connection = connection
        self._leave: Callable[[], Awaitable[None]] | None = leave
        self._on_idle = on_idle

    async def __aiter__(self) -> AsyncIterator[bytes]:
        with _httpx_errors():
            async for chunk in self._response.aiter_stream():
                self._connection.count_content(len(chunk))
                yield chunk
                await self._connection.meter.turn()

    async def aclose(self) -> None:
        """Close the body and release the pool once."""
        try:
            await self._response.aclose()
        finally:
            if self._leave is not None:
                leave, self._leave = self._leave, None
                await leave()
                await self._on_idle()
