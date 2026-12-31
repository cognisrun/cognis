from __future__ import annotations

import asyncio
import datetime
import gzip
import json
import socket
import ssl
import threading
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from ipaddress import ip_address, ip_network
from pathlib import Path
from typing import Any

import httpcore
import httpx
import pytest
import uvicorn
from anyio.streams.tls import TLSStream
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.x509.oid import NameOID

from cognis.config import load_config
from cognis.core.federation.discovery import DISCOVERY_PATH, build_discovery_document
from cognis.core.federation.identity import InstanceOrigin, canonicalize_origin, parse_handle
from cognis.core.federation.key_source import InMemoryDiscoveryStore, RemoteKeySource
from cognis.core.federation.keys import FederationKeySet
from cognis.core.federation.local import FederationUnavailableError, LocalInstance
from cognis.core.federation.tokens import (
    FederationAuthError,
    InboundRequest,
    RequestSigner,
    RequestVerifier,
)
from cognis.core.federation.transport import (
    FederationHttpClient,
    FederationUnreachableError,
    load_tls_context,
)
from cognis.core.pinned_transport import PinnedDestinationTransport

A = canonicalize_origin("https://a.example.org")
B = canonicalize_origin("https://b.example.org")

# Documentation addresses are refused like private ones, so accepted targets use the
# AS112 sinks: globally routable by definition, and they belong to nobody (RFC 7534).
PUBLIC = "192.31.196.10"
PUBLIC_2 = "192.175.48.10"
PUBLIC_V6 = "2620:4f:8000::10"


class Dns:
    """Replaces the system resolver. Each lookup takes the next scripted answer."""

    def __init__(self) -> None:
        self.answers: dict[str, list[list[str]]] = {}
        self.lookups: list[str] = []

    def set(self, host: str, *answers: list[str]) -> None:
        self.answers[host] = list(answers)

    def getaddrinfo(self, host: str, port: int, *args: Any, **kwargs: Any) -> list[Any]:
        self.lookups.append(host)
        script = self.answers.get(host)
        if script is None:
            raise socket.gaierror(socket.EAI_NONAME, "unknown host")
        addresses = script.pop(0) if len(script) > 1 else script[0]
        return [
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", (address, port, 0, 0))
            if ":" in address
            else (socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))
            for address in addresses
        ]


@pytest.fixture
def dns(monkeypatch: pytest.MonkeyPatch) -> Dns:
    fake = Dns()
    monkeypatch.setattr(socket, "getaddrinfo", fake.getaddrinfo)
    return fake


class WireStream(httpcore.AsyncNetworkStream):
    """An open connection that answers every request with an empty object."""

    def __init__(self) -> None:
        self.closed = False
        self.server_name: str | None = None

    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        return b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}"

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        pass

    async def aclose(self) -> None:
        self.closed = True

    def get_extra_info(self, info: str) -> Any:
        return None


class Wire:
    """Records where TCP connections go instead of opening them. TLS changes nothing."""

    def __init__(self) -> None:
        self.connections: list[tuple[str, int]] = []
        self.timeouts: list[float | None] = []
        self.streams: list[WireStream] = []
        self.unreachable: set[str] = set()

    async def connect(
        self, host: str, port: int, timeout: float | None = None, **kwargs: Any
    ) -> WireStream:
        self.connections.append((host, port))
        self.timeouts.append(timeout)
        if host in self.unreachable:
            raise httpcore.ConnectError("refused")
        stream = WireStream()
        self.streams.append(stream)
        return stream


@pytest.fixture
def wire(monkeypatch: pytest.MonkeyPatch) -> Wire:
    recorder = Wire()

    async def connect(self: Any, host: str, port: int, **kwargs: Any) -> WireStream:
        return await recorder.connect(host, port, **kwargs)

    async def wrap(network: Any, *, hostname: str, **options: Any) -> Any:
        recorder.streams[-1].server_name = hostname
        return network

    monkeypatch.setattr(httpcore.AnyIOBackend, "connect_tcp", connect)
    monkeypatch.setattr(TLSStream, "wrap", wrap)
    return recorder


@asynccontextmanager
async def client_for(private: str = "", **options: Any) -> AsyncIterator[Callable[..., Any]]:
    """A client for GET requests, with private destinations as an operator writes them."""
    with pytest.MonkeyPatch.context() as env:
        env.setenv("COGNIS_FEDERATION_PRIVATE_DESTINATIONS", private)
        destinations = load_config().federation_private_destinations
    client = FederationHttpClient(private_destinations=destinations, **options)

    async def get(origin: InstanceOrigin = A, target: str = "/x", **kwargs: Any) -> Any:
        return await client.request(origin, "GET", target, **{"max_response_bytes": 1000, **kwargs})

    try:
        yield get
    finally:
        await client.aclose()


# --- Destination policy ---


@pytest.mark.parametrize(
    "address",
    [
        # Private, CGNAT, loopback, link-local and metadata.
        "10.0.0.5",
        "172.16.0.5",
        "192.168.1.5",
        "100.64.0.1",
        "127.0.0.1",
        "127.8.8.8",
        "0.0.0.0",
        "169.254.169.254",
        "100.100.100.200",
        "168.63.129.16",
        "192.0.0.192",
        # Special purpose, documentation, multicast, reserved.
        "192.0.0.9",
        "192.88.99.1",
        "198.18.0.1",
        "203.0.113.5",
        "224.0.0.1",
        "239.1.1.1",
        "240.0.0.1",
        "255.255.255.255",
        "::1",
        "::",
        "fe80::1",
        "fec0::1",
        "fc00::1",
        "fd12:3456::1",
        "fd00:ec2::254",
        "ff02::1",
        "ff0e::1",
        "2001:db8::1",
        "3fff::1",
        "2001::1",
        "100::1",
        "4000::1",
        # IPv4 targets inside IPv6 addresses: mapped, compatible, NAT64, 6to4.
        "::ffff:10.0.0.5",
        "::ffff:127.0.0.1",
        "::ffff:169.254.169.254",
        "::10.0.0.5",
        "64:ff9b::10.0.0.5",
        "64:ff9b::169.254.169.254",
        "64:ff9b::127.0.0.1",
        "64:ff9b:1::10.0.0.5",
        "2002:a00:5::1",
        "2002:7f00:1::1",
        "2002:a9fe:a9fe::1",
        "2002:cb00:7105::1",
    ],
)
async def test_refused_addresses_are_never_connected(dns: Dns, wire: Wire, address: str) -> None:
    async with client_for() as get:
        for answer in ([address], [PUBLIC, address], [address, PUBLIC]):
            dns.set("a.example.org", answer)
            with pytest.raises(FederationUnreachableError, match="^federation_unreachable$"):
                await get()
    assert wire.connections == []


@pytest.mark.parametrize(
    "address",
    [
        PUBLIC,
        PUBLIC_V6,
        f"::ffff:{PUBLIC}",
        # The same IPv4 address behind a DNS64 network and as 6to4.
        "64:ff9b::c01f:c40a",
        "2002:c01f:c40a::1",
    ],
)
async def test_public_address_is_connected_exactly_as_checked(
    dns: Dns, wire: Wire, address: str
) -> None:
    dns.set("a.example.org", [address])
    async with client_for() as get:
        assert (await get()).body == b"{}"
    [(host, port)] = wire.connections
    assert (ip_address(host), port) == (ip_address(address), 443)
    assert wire.streams[0].server_name == "a.example.org"


@pytest.mark.parametrize(
    ("origin", "address"),
    [("https://10.0.0.5", "10.0.0.5"), ("https://[fd12::5]:8443", "fd12::5")],
)
async def test_ip_literal_origins_follow_the_same_policy(
    dns: Dns, wire: Wire, origin: str, address: str
) -> None:
    dns.set(address, [address])
    async with client_for() as get:
        with pytest.raises(FederationUnreachableError):
            await get(canonicalize_origin(origin))
    assert wire.connections == []
    host = origin.removeprefix("https://").removesuffix(":8443")
    prefix = 32 if "." in address else 128
    async with client_for(f"{host}={address}/{prefix}") as get:
        await get(canonicalize_origin(origin))
    assert [connected for connected, _ in wire.connections] == [address]


async def test_unknown_host_is_unreachable(dns: Dns, wire: Wire) -> None:
    dns.set("b.example.org", [])
    async with client_for() as get:
        for origin in (A, B):
            with pytest.raises(FederationUnreachableError):
                await get(origin)


@pytest.mark.parametrize(
    ("answer", "allowed"),
    [
        (["10.0.0.5"], True),
        (["10.0.0.5", "10.0.0.9"], True),
        (["::ffff:10.0.0.5"], True),
        (["fd12::5"], True),
        (["100.64.0.1"], True),
        ([PUBLIC], True),
        (["10.0.1.5"], False),
        (["10.0.0.5", "10.0.1.5"], False),
        (["127.0.0.1"], False),
        # Inside an allowed network, and still refused.
        (["100.100.100.200"], False),
        (["10.0.0.5", "169.254.169.254"], False),
        (["fd00:ec2::254"], False),
        (["fd20:ce::254"], False),
        (["::ffff:169.254.169.254"], False),
        (["64:ff9b::169.254.169.254"], False),
    ],
)
async def test_allowed_private_destination(
    dns: Dns, wire: Wire, answer: list[str], allowed: bool
) -> None:
    private = "A.example.org=10.0.0.0/24, a.example.org=100.64.0.0/10,a.example.org=fd00::/8"
    dns.set("a.example.org", answer)
    dns.set("b.example.org", ["10.0.0.5"])
    async with client_for(private) as get:
        if allowed:
            await get()
            assert [ip_address(host) for host, _ in wire.connections] == [ip_address(answer[0])]
        else:
            with pytest.raises(FederationUnreachableError):
                await get()
            assert wire.connections == []
        wire.connections.clear()
        with pytest.raises(FederationUnreachableError):
            await get(B)
        assert wire.connections == []


@pytest.mark.parametrize(
    "value",
    [
        "a.example.org",
        "a.example.org=",
        "=10.0.0.0/24",
        "a.example.org=10.0.0.5",
        "a.example.org=10.0.0.5/24",
        "a.example.org:8443=10.0.0.0/24",
        "https://a.example.org=10.0.0.0/24",
        "*.example.org=10.0.0.0/24",
        "a.example.org=0.0.0.0/0",
        "a.example.org=::/0",
        "a.example.org=192.31.196.0/24",
        "a.example.org=169.254.0.0/16",
        "a.example.org=169.254.169.254/32",
        "a.example.org=fe80::/64",
        "a.example.org=fd00:ec2::254/128",
        "a.example.org=100.100.100.200/32",
        "a.example.org=224.0.0.0/8",
        "a.example.org=10.0.0.0/24;b.example.org=10.0.0.0/24",
    ],
)
def test_invalid_private_destinations_stop_startup(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("COGNIS_FEDERATION_PRIVATE_DESTINATIONS", value)
    with pytest.raises(ValueError, match="COGNIS_FEDERATION_PRIVATE_DESTINATIONS"):
        load_config()


def test_private_destinations_are_keyed_by_canonical_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "COGNIS_FEDERATION_PRIVATE_DESTINATIONS",
        "B\u00fccher.example.org=10.0.0.0/24,[FD12:0::5]=fd12::5/128,",
    )
    assert load_config().federation_private_destinations == {
        "xn--bcher-kva.example.org": (ip_network("10.0.0.0/24"),),
        "[fd12::5]": (ip_network("fd12::5/128"),),
    }


# --- Address pinning ---


async def test_answer_that_changes_after_the_check_is_not_used(dns: Dns, wire: Wire) -> None:
    dns.set("a.example.org", [PUBLIC], ["10.0.0.5"])
    async with client_for() as get:
        await get()
        assert wire.connections == [(PUBLIC, 443)]
        assert dns.lookups == ["a.example.org"]
        # The idle connection to the public address does not bypass the new check.
        with pytest.raises(FederationUnreachableError):
            await get()
    assert wire.connections == [(PUBLIC, 443)]


async def test_idle_connection_is_reused_only_while_its_address_is_current(
    dns: Dns, wire: Wire
) -> None:
    dns.set("a.example.org", [PUBLIC], [PUBLIC], [PUBLIC_2])
    async with client_for() as get:
        for _ in range(3):
            await get()
    assert wire.connections == [(PUBLIC, 443), (PUBLIC_2, 443)]


async def test_instances_on_one_address_do_not_share_connections(dns: Dns, wire: Wire) -> None:
    dns.set("a.example.org", [PUBLIC])
    dns.set("b.example.org", [PUBLIC])
    async with client_for() as get:
        await get(A)
        await get(B)
    assert [stream.server_name for stream in wire.streams] == ["a.example.org", "b.example.org"]


async def test_next_checked_address_is_tried_when_one_does_not_answer(dns: Dns, wire: Wire) -> None:
    dns.set("a.example.org", [PUBLIC_V6, PUBLIC, PUBLIC_2])
    wire.unreachable = {PUBLIC_V6}
    async with client_for() as get:
        await get()
    assert wire.connections == [(PUBLIC_V6, 443), (PUBLIC, 443)]
    assert dns.lookups == ["a.example.org"]


async def test_attempts_are_limited_and_share_one_connect_timeout(dns: Dns, wire: Wire) -> None:
    addresses = [f"192.31.196.{number}" for number in range(1, 200)]
    dns.set("a.example.org", addresses)
    wire.unreachable = set(addresses)
    async with client_for() as get:
        with pytest.raises(FederationUnreachableError):
            await get()
    assert [host for host, _ in wire.connections] == addresses[:4]
    assert wire.timeouts[0] == pytest.approx(5 / 4, abs=0.1)
    assert all(timeout is not None and timeout <= 5 for timeout in wire.timeouts)


async def test_slow_dns_does_not_block_other_threads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    release = threading.Event()

    def hang(*args: Any, **kwargs: Any) -> list[Any]:
        release.wait(20)
        raise socket.gaierror(socket.EAI_AGAIN, "timed out")

    monkeypatch.setattr(socket, "getaddrinfo", hang)
    async with client_for() as get:
        # More lookups than the default thread pool ever has workers.
        requests = [asyncio.create_task(get()) for _ in range(100)]
        try:
            await asyncio.sleep(0.05)
            assert await asyncio.wait_for(asyncio.to_thread(lambda: "free"), 2) == "free"
        finally:
            release.set()
        results = await asyncio.gather(*requests, return_exceptions=True)
    assert {type(result) for result in results} == {FederationUnreachableError}


# --- Connection pools ---


def policy(url: httpx.URL) -> tuple[str, ...]:
    return (PUBLIC,)


async def test_idle_connections_are_bounded_and_active_ones_survive(wire: Wire) -> None:
    transport = PinnedDestinationTransport(policy, endpoint_name="Test", max_pools=3)
    async with httpx.AsyncClient(transport=transport) as client:
        async with client.stream("GET", "https://busy.example.org/") as busy:
            for number in range(20):
                await client.get(f"https://host-{number}.example.org/")
                assert sum(not stream.closed for stream in wire.streams) <= 4
            assert not wire.streams[0].closed
            assert await busy.aread() == b"{}"
        await client.get("https://last.example.org/")
        assert sum(not stream.closed for stream in wire.streams) <= 3
    assert all(stream.closed for stream in wire.streams)


async def test_many_active_hosts_are_closed_once_idle(wire: Wire) -> None:
    transport = PinnedDestinationTransport(policy, endpoint_name="Test", max_pools=3)
    async with httpx.AsyncClient(transport=transport) as client:
        responses = [
            await client.send(
                client.build_request("GET", f"https://host-{number}.example.org/"), stream=True
            )
            for number in range(10)
        ]
        assert not any(stream.closed for stream in wire.streams)
        for response in responses:
            await response.aread()
        assert sum(not stream.closed for stream in wire.streams) == 3


def test_tls_verification_cannot_be_turned_off() -> None:
    for context in (ssl._create_unverified_context(), ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)):
        context.check_hostname = False
        with pytest.raises(ValueError, match="verify"):
            FederationHttpClient(private_destinations={}, ssl_context=context)


# --- Real TLS connections on the loopback interface ---


class Authority:
    """A throwaway CA that issues server certificates."""

    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Test CA")])
        self.certificate = self._certificate(self.name, self.key.public_key(), ca=True)
        self.path = directory / "ca.pem"
        self.path.write_bytes(self.certificate.public_bytes(serialization.Encoding.PEM))

    def _certificate(
        self,
        subject: x509.Name,
        key: ec.EllipticCurvePublicKey | rsa.RSAPublicKey,
        *,
        ca: bool,
        name: str = "",
    ) -> x509.Certificate:
        now = datetime.datetime.now(datetime.UTC)
        builder = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(self.name)
            .public_key(key)
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=2))
            .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_public_key(self.key.public_key()),
                critical=False,
            )
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key), critical=False)
        )
        if name:
            names = x509.SubjectAlternativeName([x509.DNSName(name)])
            builder = builder.add_extension(names, critical=False)
        return builder.sign(self.key, hashes.SHA256())

    def issue(self, name: str, key: rsa.RSAPrivateKey | None = None) -> Path:
        """Return a PEM file with a key and certificate for a host name."""
        key = key or ec.generate_private_key(ec.SECP256R1())
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
        certificate = self._certificate(subject, key.public_key(), ca=False, name=name)
        path = self.directory / f"{name}.pem"
        path.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
            + certificate.public_bytes(serialization.Encoding.PEM)
        )
        return path

    def client_context(self) -> ssl.SSLContext:
        return ssl.create_default_context(cafile=str(self.path))


@pytest.fixture(scope="module")
def authority(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Authority]:
    yield Authority(tmp_path_factory.mktemp("ca"))


Respond = Callable[[asyncio.StreamWriter], Any]


class TlsServer:
    """Answers every request with scripted bytes and records what arrived."""

    def __init__(self, respond: bytes | Respond) -> None:
        self._respond = respond
        self.requests: list[bytes] = []
        self.origin = A

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                self.requests.append(await reader.readuntil(b"\r\n\r\n"))
                if isinstance(self._respond, bytes):
                    writer.write(self._respond)
                    await writer.drain()
                else:
                    await self._respond(writer)
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()


LOOPBACK = "a.example.org=127.0.0.0/8,b.example.org=127.0.0.0/8"


@asynccontextmanager
async def serve(
    authority: Authority, dns: Dns, respond: bytes | Respond, *, certificate: str = "a.example.org"
) -> AsyncIterator[TlsServer]:
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.load_cert_chain(authority.issue(certificate))
    script = TlsServer(respond)
    server = await asyncio.start_server(script.handle, "127.0.0.1", 0, ssl=context)
    port = server.sockets[0].getsockname()[1]
    script.origin = canonicalize_origin(f"https://a.example.org:{port}")
    dns.set("a.example.org", ["127.0.0.1"])
    try:
        yield script
    finally:
        server.close()


def answer(body: bytes = b"{}", *headers: str, status: str = "200 OK") -> bytes:
    lines = [f"HTTP/1.1 {status}", f"Content-Length: {len(body)}", *headers]
    return "\r\n".join(lines).encode() + b"\r\n\r\n" + body


async def test_request_reaches_the_instance_with_its_own_host_name(
    monkeypatch: pytest.MonkeyPatch, authority: Authority, dns: Dns
) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:9")
    monkeypatch.setenv("ALL_PROXY", "http://127.0.0.1:9")
    target = "/federation/v1/a%2Fb%20c//d;e=1?x=%7E~&y=[1]"
    async with (
        serve(authority, dns, answer(b"no", status="404 Not Found")) as server,
        client_for(LOOPBACK, ssl_context=authority.client_context()) as get,
    ):
        response = await get(server.origin, target)
    assert (response.status, response.body) == (404, b"no")
    [request] = server.requests
    assert request.startswith(f"GET {target} HTTP/1.1\r\n".encode())
    assert f"\r\nHost: {server.origin.removeprefix('https://')}\r\n".encode() in request


async def test_unusable_first_address_falls_back_on_a_real_network(
    authority: Authority, dns: Dns
) -> None:
    private = f"{LOOPBACK},a.example.org=::1/128"
    async with (
        serve(authority, dns, answer()) as server,
        client_for(private, ssl_context=authority.client_context()) as get,
    ):
        # Nothing listens on ::1.
        dns.set("a.example.org", ["::1", "127.0.0.1"])
        assert (await get(server.origin)).status == 200


@pytest.mark.parametrize("trust", ["wrong name", "unknown authority"])
async def test_unverified_certificate_is_refused(
    monkeypatch: pytest.MonkeyPatch, authority: Authority, dns: Dns, trust: str
) -> None:
    options: dict[str, Any] = {}
    if trust == "wrong name":
        options["ssl_context"] = authority.client_context()
    else:
        # Trust does not come from the environment either.
        monkeypatch.setenv("SSL_CERT_FILE", str(authority.path))
    certificate = "b.example.org" if trust == "wrong name" else "a.example.org"
    async with (
        serve(authority, dns, answer(), certificate=certificate) as server,
        client_for(LOOPBACK, **options) as get,
    ):
        with pytest.raises(FederationUnreachableError):
            await get(server.origin)
    assert server.requests == []


async def test_operator_authorities_are_added_to_the_public_ones(
    monkeypatch: pytest.MonkeyPatch, authority: Authority, dns: Dns
) -> None:
    monkeypatch.setenv("COGNIS_FEDERATION_CA_FILE", str(authority.path))
    context = load_tls_context(load_config().federation_ca_file)
    async with (
        serve(authority, dns, answer()) as server,
        client_for(LOOPBACK, ssl_context=context) as get,
    ):
        assert (await get(server.origin)).status == 200
    public = {item["serialNumber"] for item in load_tls_context(None).get_ca_certs()}
    trusted = {item["serialNumber"] for item in context.get_ca_certs()}
    assert len(public) > 50
    [added] = trusted - public
    assert int(added, 16) == authority.certificate.serial_number
    assert trusted > public


@pytest.mark.parametrize("content", [None, b"", b"not a certificate"])
def test_unusable_authority_file_makes_federation_unavailable(
    tmp_path: Path, content: bytes | None
) -> None:
    path = tmp_path / "ca.pem"
    if content is not None:
        path.write_bytes(content)
    with pytest.raises(FederationUnavailableError) as caught:
        load_tls_context(path)
    assert caught.value.reason.value == "federation_ca_invalid"


@pytest.mark.parametrize("status", ["301 Moved", "302 Found", "307 Temporary Redirect"])
async def test_redirect_is_refused_and_not_followed(
    authority: Authority, dns: Dns, status: str
) -> None:
    redirect = answer(b"", "Location: https://b.example.org/", status=status)
    async with (
        serve(authority, dns, redirect) as server,
        client_for(LOOPBACK, ssl_context=authority.client_context()) as get,
    ):
        with pytest.raises(FederationUnreachableError):
            await get(server.origin)
    assert len(server.requests) == 1
    assert "b.example.org" not in dns.lookups


async def endless(writer: asyncio.StreamWriter) -> None:
    writer.write(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n")
    while True:
        writer.write(b"64\r\n" + b"x" * 100 + b"\r\n")
        await writer.drain()


async def until_close(writer: asyncio.StreamWriter) -> None:
    writer.write(b"HTTP/1.1 200 OK\r\n\r\n" + b"x" * 1001)
    writer.close()


@pytest.mark.parametrize(
    "respond",
    [
        answer(b"x" * 1001),
        endless,
        until_close,
        answer(gzip.compress(b"x" * 1_000_000), "Content-Encoding: gzip"),
        answer(b"{}", "Content-Encoding: br"),
        b"HTTP/1.1 200 OK\r\nX: " + b"x" * 200_000 + b"\r\n\r\n",
        b"not http\r\n\r\n",
        b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\nContent-Length: 6\r\n\r\nhello",
    ],
    ids=[
        "declared",
        "chunked",
        "until close",
        "gzip",
        "unknown encoding",
        "header",
        "not http",
        "two lengths",
    ],
)
async def test_oversized_or_undecodable_response_is_refused(
    authority: Authority, dns: Dns, respond: bytes | Respond
) -> None:
    async with (
        serve(authority, dns, respond) as server,
        client_for(LOOPBACK, ssl_context=authority.client_context()) as get,
    ):
        with pytest.raises(FederationUnreachableError):
            await get(server.origin, timeout=5)


async def test_declared_size_is_refused_before_the_body_arrives(
    authority: Authority, dns: Dns
) -> None:
    promise = b"HTTP/1.1 200 OK\r\nContent-Length: 1001\r\n\r\n"
    async with (
        serve(authority, dns, promise) as server,
        client_for(LOOPBACK, ssl_context=authority.client_context()) as get,
        asyncio.timeout(5),
    ):
        with pytest.raises(FederationUnreachableError):
            await get(server.origin, timeout=60)


async def test_response_of_exactly_the_cap_is_returned(authority: Authority, dns: Dns) -> None:
    async with (
        serve(authority, dns, answer(b"x" * 1000)) as server,
        client_for(LOOPBACK, ssl_context=authority.client_context()) as get,
    ):
        assert len((await get(server.origin)).body) == 1000


async def trickle(writer: asyncio.StreamWriter) -> None:
    writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 900\r\n\r\n")
    for _ in range(900):
        writer.write(b"x")
        await writer.drain()
        await asyncio.sleep(0.02)


async def test_slow_answer_ends_at_the_total_timeout(authority: Authority, dns: Dns) -> None:
    async with (
        serve(authority, dns, trickle) as server,
        client_for(LOOPBACK, ssl_context=authority.client_context()) as get,
    ):
        async with asyncio.timeout(5):
            with pytest.raises(FederationUnreachableError):
                await get(server.origin, timeout=0.3)


async def test_requests_that_end_together_leave_the_host_reachable(
    authority: Authority, dns: Dns
) -> None:
    """There are more of them than places, and one gets its place when it gives up."""
    silent = True

    async def respond(writer: asyncio.StreamWriter) -> None:
        if not silent:
            writer.write(answer())

    async with (
        serve(authority, dns, respond) as server,
        client_for(LOOPBACK, ssl_context=authority.client_context()) as get,
    ):
        for _ in range(3):
            await asyncio.gather(
                *(get(server.origin, timeout=0.3) for _ in range(24)), return_exceptions=True
            )
        silent = False
        assert (await get(server.origin)).status == 200


async def test_cookies_are_neither_stored_nor_sent(authority: Authority, dns: Dns) -> None:
    async with (
        serve(authority, dns, answer(b"{}", "Set-Cookie: track=1; Path=/")) as server,
        client_for(LOOPBACK, ssl_context=authority.client_context()) as get,
    ):
        await get(server.origin)
        await get(server.origin)
    assert len(server.requests) == 2
    assert b"cookie" not in server.requests[1].lower()


@pytest.mark.parametrize("target", ["/a/../b", "/a b", "a", "/a#b", "/a?", "//a/./b"])
async def test_target_that_would_be_rewritten_is_a_caller_error(
    dns: Dns, wire: Wire, target: str
) -> None:
    async with client_for() as get:
        with pytest.raises(ValueError):
            await get(A, target)
    assert wire.connections == []


# --- Two instances ---


class Instance:
    """An instance reduced to discovery and one verified endpoint, on a real server."""

    def __init__(self, name: str, authority: Authority, http: str) -> None:
        self._socket = socket.create_server(("127.0.0.1", 0))
        host = f"{name}.example.org"
        port = self._socket.getsockname()[1]
        self.local = LocalInstance(
            canonicalize_origin(f"https://{host}:{port}"), FederationKeySet.generate()
        )
        self.client = self.client_as(self.local, authority)
        self.store = InMemoryDiscoveryStore()
        self.keys = RemoteKeySource(fetch=self.client.fetch_discovery, store=self.store)
        self.allowed: set[str] = set()
        self.verifier = RequestVerifier(
            origin=self.local.origin, is_active_toward=self._is_allowed, keys=self.keys
        )
        certificate = str(authority.issue(host))
        self.server = uvicorn.Server(
            uvicorn.Config(
                self._app,
                http=http,  # type: ignore[arg-type]
                interface="asgi3",
                ws="none",
                lifespan="off",
                log_config=None,
                ssl_certfile=certificate,
                ssl_keyfile=certificate,
            )
        )

    @staticmethod
    def client_as(local: LocalInstance, authority: Authority) -> FederationHttpClient:
        return FederationHttpClient(
            private_destinations={
                f"{name}.example.org": (ip_network("127.0.0.1/32"),) for name in "ab"
            },
            signer=RequestSigner(local),
            ssl_context=authority.client_context(),
        )

    async def _is_allowed(self, origin: InstanceOrigin) -> bool:
        return origin in self.allowed

    async def _app(self, scope: Any, receive: Any, send: Any) -> None:
        async def body() -> AsyncIterator[bytes]:
            more = True
            while more:
                message = await receive()
                more = message.get("more_body", False)
                yield message.get("body", b"")

        if scope["path"] == DISCOVERY_PATH:
            document = build_discovery_document(
                origin=self.local.origin, key_set=self.local.key_set, software_version="1"
            )
            status, content = 200, document.model_dump_json().encode()
        else:
            request = InboundRequest(
                method=scope["method"],
                raw_path=scope["raw_path"],
                query_string=scope["query_string"],
                headers=scope["headers"],
                client_ip=scope["client"][0],
                body=body(),
            )
            try:
                verified = await self.verifier.verify(request, max_body_bytes=1000)
                status = 200
                content = json.dumps(
                    [verified.issuer, str(verified.subject), verified.body.decode()]
                ).encode()
            except FederationAuthError as exc:
                status, content = 401, str(exc).encode()
        await send({"type": "http.response.start", "status": status, "headers": []})
        await send({"type": "http.response.body", "body": content})

    @asynccontextmanager
    async def running(self) -> AsyncIterator[Instance]:
        task = asyncio.create_task(self.server.serve(sockets=[self._socket]))
        try:
            async with asyncio.timeout(10):
                while not self.server.started:
                    await asyncio.sleep(0.01)
            yield self
        finally:
            self.server.should_exit = True
            await task

    async def close_client(self) -> None:
        """Hang up first: a server waits 30 seconds for an idle TLS peer to do so."""
        await self.keys.aclose()
        await self.client.aclose()


@pytest.mark.parametrize("http", ["h11", "httptools"])
async def test_two_instances_federate(authority: Authority, dns: Dns, http: str) -> None:
    dns.set("a.example.org", ["127.0.0.1"])
    dns.set("b.example.org", ["127.0.0.1"])
    a, b = Instance("a", authority, http), Instance("b", authority, http)
    alice = parse_handle(f"@alice@{a.local.origin.removeprefix('https://')}")
    target = "/federation/v1/documents/a%2Fb%20c//d?x=%7E~&y=1"

    async def call(client: FederationHttpClient = a.client, **options: Any) -> Any:
        return await client.request(
            b.local.origin,
            "POST",
            target,
            max_response_bytes=1000,
            **{"subject": alice, "body": b"hello", **options},
        )

    async with a.running(), b.running():
        try:
            # Not allowed: refused, and B asks A nothing.
            dns.lookups.clear()
            assert (await call()).status == 401
            assert dns.lookups == ["b.example.org"]

            b.allowed = {a.local.origin}
            response = await call()
            assert response.status == 200, response.body
            assert json.loads(response.body) == [a.local.origin, str(alice), "hello"]
            assert await b.store.load(a.local.origin) is not None

            # A key that A does not publish.
            impostor = Instance.client_as(
                LocalInstance(a.local.origin, FederationKeySet.generate()), authority
            )
            try:
                refused = await call(impostor)
            finally:
                await impostor.aclose()
            unsigned = await call(subject=None)
            assert (refused.status, refused.body) == (unsigned.status, unsigned.body)
            assert refused.status == 401
        finally:
            await a.close_client()
            await b.close_client()
