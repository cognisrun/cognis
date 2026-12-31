"""Reading what other servers send leaves the event loop to everybody else.

A server has little room for anything that is no content, before, in and after its answer, and below
TLS. Libraries skip it without a word, so no limit on an answer's body counts it. All servers together
share the time that their answers may take (docs/specs/08-federation.md, sections 6.4 and 6.7).
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import socket
import ssl
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from cognis.core.federation.identity import InstanceOrigin, canonicalize_origin
from cognis.core.federation.tokens import ALGORITHM, TOKEN_TYPE
from cognis.core.federation.transport import FederationUnreachableError, load_tls_context
from cognis.core.federation.wire import encode_base64url
from cognis.core.pinned_transport import PinnedDestinationTransport
from tests.unit.test_federation_transport import (  # noqa: F401
    LOOPBACK,
    Authority,
    Dns,
    answer,
    client_for,
    dns,
    serve,
)
from tests.unit.test_federation_two_instances import instances

# Each says that the answer comes later. A server may send any number of them.
NOT_YET = b"HTTP/1.1 100 \r\n\r\n"
MEGABYTE = 1024 * 1024
CHUNKED = b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"
HINT = b"HTTP/1.1 103 Early Hints\r\nLink: </" + b"x" * 2000 + b".css>; rel=preload\r\n\r\n"


@pytest.fixture
def authority(tmp_path: Path) -> Authority:
    return Authority(tmp_path)


async def not_yet(writer: asyncio.StreamWriter) -> None:
    """Say it 500,000 times, which takes seven seconds on a line of 10 Mbit/s."""
    block = NOT_YET * (64 * 1024 // len(NOT_YET))
    for _ in range(8 * MEGABYTE // len(block)):
        writer.write(block)
        await writer.drain()
    writer.write(answer(status="404 Not Found"))
    await writer.drain()


async def test_a_server_that_never_begins_its_answer_is_given_up(
    authority: Authority,
    dns: Dns,  # noqa: F811
) -> None:
    """Every request of federation goes this way: also those to external agents and their token
    endpoints, and pushes."""
    async with (
        serve(authority, dns, not_yet) as server,
        client_for(LOOPBACK, ssl_context=authority.client_context()) as get,
    ):
        used = time.thread_time()
        with pytest.raises(FederationUnreachableError):
            await get(server.origin)
        used = time.thread_time() - used
    assert used < 1


@pytest.fixture
async def attacked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, authority: Authority
) -> AsyncIterator[str]:
    async with instances("sqlite", tmp_path, monkeypatch, authority, a="alice") as [a]:
        yield a.origin


async def test_nobody_without_an_account_keeps_an_open_instance_busy(
    attacked: str, authority: Authority
) -> None:
    """One request with an invented token names the server that is asked for its key."""
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(authority.issue("c.example.org"))
    asked = asyncio.Event()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(asyncio.IncompleteReadError, OSError):
            await reader.readuntil(b"\r\n\r\n")
            asked.set()
            await not_yet(writer)
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=context)
    issuer = f"https://c.example.org:{server.sockets[0].getsockname()[1]}"
    address = f"https://127.0.0.1:{attacked.rpartition(':')[2]}"
    async with httpx.AsyncClient(verify=False, base_url=address, timeout=60) as stranger:
        used = time.thread_time()
        refused = await stranger.post(
            "/federation/v1/events",
            content=b"{}",
            headers={"Authorization": f"Bearer {invented(issuer, attacked)}"},
        )
        used = time.thread_time() - used
    server.close()
    assert refused.status_code == 401 and asked.is_set()
    assert used < 1


def invented(issuer: str, audience: str) -> str:
    now = int(time.time())
    header = {"alg": ALGORITHM, "typ": TOKEN_TYPE, "kid": "k"}
    claims = {"iss": issuer, "aud": audience, "sub": "x", "jti": "t" * 16, "htm": "POST"}
    claims |= {"htu": "/federation/v1/events", "bsh": "b"}
    members = json.dumps({**claims, "iat": now, "exp": now + 60}).encode()
    return ".".join(map(encode_base64url, (json.dumps(header).encode(), members, b"none")))


@pytest.mark.parametrize(
    "respond",
    [
        NOT_YET * 3000 + answer(),
        HINT * 20 + answer(),
        answer(b"{}", *["a:"] * 10_000),
        CHUNKED + b"2;" + b"x" * 50_000 + b"\r\n{}\r\n0\r\n\r\n",
        CHUNKED + (b"1;" + b"x" * 10_000 + b"\r\nx\r\n") * 20 + b"0\r\n\r\n",
        # Content does not save up room for later.
        CHUNKED + b"2710\r\n" + b"x" * 10_000 + b"\r\n0\r\n" + b"a:\r\n" * 10_000 + b"\r\n",
    ],
    ids=["not yet", "hints", "headers", "long extension", "many extensions", "trailers"],
)
async def test_what_is_no_content_is_limited_wherever_it_stands(
    authority: Authority,
    dns: Dns,  # noqa: F811
    respond: bytes,
) -> None:
    async with (
        serve(authority, dns, respond) as server,
        client_for(LOOPBACK, ssl_context=authority.client_context()) as get,
    ):
        with pytest.raises(FederationUnreachableError):
            await get(server.origin, max_response_bytes=20_000)


async def test_a_server_cannot_switch_to_a_protocol_that_nobody_asked_for(
    authority: Authority,
    dns: Dns,  # noqa: F811
) -> None:
    switch = b"HTTP/1.1 101 Switching Protocols\r\nConnection: upgrade\r\nUpgrade: x\r\n\r\nhello"
    async with (
        serve(authority, dns, switch) as server,
        client_for(LOOPBACK, ssl_context=authority.client_context()) as get,
    ):
        with pytest.raises(FederationUnreachableError):
            await get(server.origin)


@pytest.mark.parametrize(
    ("respond", "size"),
    [
        (NOT_YET + HINT * 2 + answer(b"{}", f"X-Policy: {'x' * 8000}"), 2),
        # Some servers write every size with eight digits, and an agent can send single letters.
        (CHUNKED + b"00000001\r\nx\r\n" * 3000 + b"0\r\nX-Checksum: 1\r\n\r\n", 3000),
    ],
    ids=["hints", "small chunks"],
)
async def test_an_honest_answer_has_enough_room(
    authority: Authority,
    dns: Dns,  # noqa: F811
    respond: bytes,
    size: int,
) -> None:
    async with (
        serve(authority, dns, respond) as server,
        client_for(LOOPBACK, ssl_context=authority.client_context()) as get,
    ):
        assert len((await get(server.origin, max_response_bytes=5000)).body) == size


async def test_every_answer_on_a_kept_connection_has_room_of_its_own(
    authority: Authority,
    dns: Dns,  # noqa: F811
) -> None:
    connections = set()

    async def respond(writer: asyncio.StreamWriter) -> None:
        connections.add(writer.get_extra_info("peername"))
        writer.write(answer(b"", f"X-Policy: {'x' * 12_000}"))

    async with (
        serve(authority, dns, respond) as server,
        client_for(LOOPBACK, ssl_context=authority.client_context()) as get,
    ):
        for _ in range(3):
            assert (await get(server.origin)).status == 200
    assert len(server.requests) == 3 and len(connections) == 1


def dh_parameters(modulus: int) -> str:
    """Write a group of 2,048 bits as PEM. No library does that for a number that is no prime."""
    numbers = b"\x02\x82\x01\x01\x00" + modulus.to_bytes(256) + b"\x02\x01\x02"
    content = base64.encodebytes(b"\x30\x82" + len(numbers).to_bytes(2) + numbers).decode()
    return f"-----BEGIN DH PARAMETERS-----\n{content}-----END DH PARAMETERS-----\n"


@pytest.mark.parametrize(("ciphers", "status"), [("DHE+AESGCM", None), ("ECDHE+AESGCM", 200)])
async def test_a_server_cannot_choose_how_long_a_handshake_takes(
    authority: Authority,
    dns: Dns,  # noqa: F811
    tmp_path: Path,
    ciphers: str,
    status: int | None,
) -> None:
    """With DHE it chooses the group, and one of 10,000 bits takes seconds on the event loop.

    This one is small, because a handshake that succeeds with it would do so with any other.
    """
    (tmp_path / "dh.pem").write_text(dh_parameters(3**1300 % 2**2047 | 2**2047 | 1))
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    context.load_cert_chain(authority.issue("a.example.org", key))
    context.load_dh_params(tmp_path / "dh.pem")
    context.maximum_version = ssl.TLSVersion.TLSv1_2
    context.set_ciphers(ciphers)

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        with contextlib.suppress(asyncio.IncompleteReadError):
            await reader.readuntil(b"\r\n\r\n")
            writer.write(answer())
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=context)
    origin = canonicalize_origin(f"https://a.example.org:{server.sockets[0].getsockname()[1]}")
    dns.set("a.example.org", ["127.0.0.1"])
    async with client_for(LOOPBACK, ssl_context=load_tls_context(authority.path)) as get:
        if status is None:
            with pytest.raises(FederationUnreachableError):
                await get(origin)
        else:
            assert (await get(origin)).status == status
    server.close()


# --- Many small steps ---


class Line:
    """The server's end of a connection, after it got a request.

    TLS happens in memory, so the server decides what is in a record, and can send something else.
    """

    def __init__(self, connection: socket.socket, context: ssl.SSLContext) -> None:
        self._connection = connection
        self._received, self._sealed = ssl.MemoryBIO(), ssl.MemoryBIO()
        self._tls = context.wrap_bio(self._received, self._sealed, server_side=True)
        self._finish(self._tls.do_handshake)
        self._finish(self._tls.read)

    def _finish(self, step: Callable[[], object]) -> None:
        while True:
            with contextlib.suppress(ssl.SSLWantReadError):
                step()
                break
            self.send()
            if not (data := self._connection.recv(65536)):
                raise ConnectionError
            self._received.write(data)
        self.send()

    def send(self, *records: bytes) -> None:
        """Send each of them in a record of its own."""
        for record in records:
            self._tls.write(record)
        self.send_raw(self._sealed.read())

    def send_raw(self, data: bytes) -> None:
        self._connection.sendall(data)


@contextlib.contextmanager
def servers(
    authority: Authority,
    dns: Dns,  # noqa: F811
    behave: Callable[[Line], None],
    *,
    number: int = 1,
    tickets: int = 2,
    chain: int = 0,
) -> Iterator[list[InstanceOrigin]]:
    """Run servers for one connection each, in threads, so nobody counts the time that they take."""
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    certificate = authority.issue("a.example.org")
    certificate.write_bytes(certificate.read_bytes() + authority.path.read_bytes() * chain)
    context.load_cert_chain(certificate)
    context.num_tickets = tickets

    def run(listener: socket.socket) -> None:
        with contextlib.suppress(OSError):
            connection, _ = listener.accept()
            with connection:
                connection.settimeout(60)
                behave(Line(connection, context))

    listeners = [socket.create_server(("127.0.0.1", 0)) for _ in range(number)]
    threads = [threading.Thread(target=run, args=(listener,)) for listener in listeners]
    dns.set("a.example.org", ["127.0.0.1"])
    for listener, thread in zip(listeners, threads, strict=True):
        listener.settimeout(60)
        thread.start()
    try:
        yield [
            canonicalize_origin(f"https://a.example.org:{listener.getsockname()[1]}")
            for listener in listeners
        ]
    finally:
        for listener, thread in zip(listeners, threads, strict=True):
            thread.join()
            listener.close()


def single_bytes(line: Line) -> None:
    """Each byte of content makes room for the others."""
    line.send(CHUNKED)
    while True:
        line.send(*[bytes([byte]) for byte in b"1;xxxxxxxx\r\nx\r\n" * 100])


def tiny_chunks(line: Line) -> None:
    line.send(CHUNKED)
    while True:
        line.send(b"1;xxxxxxxx\r\nx\r\n" * 1000)


def slow_headers(line: Line) -> None:
    line.send(*[bytes([byte]) for byte in answer(b"{}", f"X-Policy: {'x' * 16_000}")])
    while True:
        line.send(b"x")


@contextlib.asynccontextmanager
async def read_by(get: Callable[..., Any], origins: list[InstanceOrigin]) -> AsyncIterator[None]:
    """Read from all of these servers, and give up in the end."""
    options = {"max_response_bytes": MEGABYTE, "timeout": 60}
    reading = [asyncio.create_task(get(origin, **options)) for origin in origins]
    # The handshakes are not what this is about.
    await asyncio.sleep(1)
    try:
        yield
        assert not any(task.done() for task in reading)
    finally:
        for task in reading:
            task.cancel()
        await asyncio.wait(reading)


@pytest.mark.parametrize("behave", [single_bytes, tiny_chunks, slow_headers])
async def test_all_servers_together_leave_most_of_the_time_to_everybody_else(
    authority: Authority,
    dns: Dns,  # noqa: F811
    behave: Callable[[Line], None],
) -> None:
    async with client_for(LOOPBACK, ssl_context=authority.client_context()) as get:
        with servers(authority, dns, behave, number=20) as origins:
            async with read_by(get, origins):
                used, started = time.thread_time(), time.monotonic()
                await asyncio.sleep(3)
                share = (time.thread_time() - used) / (time.monotonic() - started)
    # Of a processor. They would take all of it.
    assert share < 1 / 3


@pytest.mark.parametrize(
    ("respond", "size"),
    [(answer(), 2), (CHUNKED + b"1\r\nx\r\n" * 1000 + b"0\r\n\r\n", 1000)],
    ids=["at once", "in small parts"],
)
async def test_an_honest_server_is_heard_between_hostile_ones(
    authority: Authority,
    dns: Dns,  # noqa: F811
    respond: bytes,
    size: int,
) -> None:
    """It waits for each of them once in a while, and never until one of them is done."""
    async with (
        serve(authority, dns, respond) as honest,
        client_for(LOOPBACK, ssl_context=authority.client_context()) as get,
    ):
        with servers(authority, dns, single_bytes, number=10) as origins:
            async with read_by(get, origins):
                used = time.thread_time()
                for _ in range(3):
                    assert len((await get(honest.origin)).body) == size
                used = time.thread_time() - used
    # About 0.6, and twice that on a busy machine.
    assert used < 3


async def test_others_have_their_turn_between_the_parts_of_an_answer(
    authority: Authority,
    dns: Dns,  # noqa: F811
) -> None:
    """All of it is there after a single read."""
    turns, in_one_turn = 0, 0

    def turn() -> None:
        nonlocal turns, next_turn
        turns += 1
        next_turn = loop.call_soon(turn)

    loop = asyncio.get_running_loop()
    transport = PinnedDestinationTransport(
        lambda url: ("127.0.0.1",), endpoint_name="Test", ssl_context=authority.client_context()
    )
    async with (
        serve(authority, dns, CHUNKED + b"1\r\nx\r\n" * 2000 + b"0\r\n\r\n") as server,
        httpx.AsyncClient(transport=transport) as client,
        client.stream("GET", server.origin) as response,
    ):
        next_turn = loop.call_soon(turn)
        before, parts = turns, 0
        async for _ in response.aiter_raw():
            parts = parts + 1 if turns == before else 1
            before, in_one_turn = turns, max(in_one_turn, parts)
        next_turn.cancel()
    assert in_one_turn <= 200


async def test_tickets_need_the_same_room_as_everything_else(
    authority: Authority,
    dns: Dns,  # noqa: F811
) -> None:
    """TLS keeps them for itself, and reads on until something else comes."""
    async with client_for(LOOPBACK, ssl_context=authority.client_context()) as get:
        with servers(authority, dns, lambda line: line.send(answer()), tickets=20) as [origin]:
            assert (await get(origin)).status == 200
        with (
            servers(authority, dns, lambda line: line.send(answer()), tickets=3000) as [origin],
            pytest.raises(FederationUnreachableError),
        ):
            await get(origin)


async def test_a_broken_record_is_an_answer_that_cannot_be_used(
    authority: Authority,
    dns: Dns,  # noqa: F811
) -> None:
    def behave(line: Line) -> None:
        line.send(b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\n\r\nhel")
        line.send_raw(b"\x17\x03\x03\x00\x20" + bytes(32))

    async with client_for(LOOPBACK, ssl_context=authority.client_context()) as get:
        with (
            servers(authority, dns, behave) as [origin],
            pytest.raises(FederationUnreachableError),
        ):
            await get(origin)


def large_file(line: Line) -> None:
    line.send(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % (20 * MEGABYTE))
    for _ in range(20 * 64):
        line.send(bytes(16 * 1024))


def writing_agent(line: Line) -> None:
    """300 events in a second, for two seconds."""
    line.send(CHUNKED)
    started = time.monotonic()
    for number in range(600):
        line.send(b"96\r\n" + b"x" * 150 + b"\r\n")
        time.sleep(max(started + number / 300 - time.monotonic(), 0))
    line.send(b"0\r\n\r\n")


@pytest.mark.parametrize(
    ("behave", "size"), [(large_file, 20 * MEGABYTE), (writing_agent, 600 * 150)]
)
async def test_nobody_notices_how_files_and_agents_are_read(
    authority: Authority,
    dns: Dns,  # noqa: F811
    behave: Callable[[Line], None],
    size: int,
) -> None:
    """It takes one second and two. The limit is far above that, for a busy machine."""
    async with client_for(LOOPBACK, ssl_context=authority.client_context()) as get:
        with servers(authority, dns, behave, number=4) as origins:
            answers = await asyncio.gather(
                *(get(origin, max_response_bytes=size, timeout=8) for origin in origins)
            )
    assert [len(answer.body) for answer in answers] == [size] * 4


async def test_a_long_chain_of_certificates_fits(
    authority: Authority,
    dns: Dns,  # noqa: F811
) -> None:
    size = len(ssl.PEM_cert_to_DER_cert(authority.path.read_text()))
    async with client_for(LOOPBACK, ssl_context=authority.client_context()) as get:
        with servers(authority, dns, lambda line: line.send(answer()), chain=20 * 1024 // size) as [
            origin
        ]:
            assert (await get(origin)).status == 200
