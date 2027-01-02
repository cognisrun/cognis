"""Where the controller sends requests of the MCP servers it hosts.

Every request passes the real destination check and the real redirect refusal of
``controller_mcp.destination_transport``; only name resolution and the socket below the
checked address are replaced: requests reach in-memory ASGI apps by host name.
"""

from __future__ import annotations

import base64
import socket
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from cognis.core import controller_mcp
from cognis.core.mcp_oauth import MCPOAuthError, MCPOAuthService
from cognis.core.mcp_oauth_network import (
    controller_hosted_oauth,
    resolve_controller_mcp_destination,
    resolve_oauth_destination,
)
from cognis.core.pinned_transport import PinnedDestinationTransport
from cognis.mcp_runtime import _probe_http_authorization
from tests.unit.package_env import package_env
from tests.unit.test_controller_mcp import TOKEN, FakeService, _server

BACKENDS = pytest.mark.parametrize("backend", ["sqlite", "postgres"])
PUBLIC = "93.184.215.14"


def _resolve_to(monkeypatch: pytest.MonkeyPatch, addresses: dict[str, str]) -> None:
    def getaddrinfo(host: str, port: int, *args: Any, **kwargs: Any) -> list[Any]:
        address = addresses[host]
        family = socket.AF_INET6 if ":" in address else socket.AF_INET
        return [(family, socket.SOCK_STREAM, 6, "", (address, port))]

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)


@pytest.mark.parametrize(
    ("url", "resolved", "allowed"),
    [
        ("https://tasks.example.org/mcp", PUBLIC, True),
        ("http://tasks.example.org/mcp", PUBLIC, False),
        # The OAuth development exception for localhost does not apply.
        ("https://localhost/mcp", "127.0.0.1", False),
        ("https://127.0.0.1/mcp", None, False),
        ("https://[::1]/mcp", None, False),
        ("https://tasks.example.org/mcp", "10.0.0.5", False),
        ("https://tasks.example.org/mcp", "192.168.1.2", False),
        # Cloud metadata, shared address space, IPv4-mapped loopback, ULA.
        ("https://tasks.example.org/mcp", "169.254.169.254", False),
        ("https://tasks.example.org/mcp", "100.64.0.1", False),
        ("https://tasks.example.org/mcp", "::ffff:127.0.0.1", False),
        ("https://tasks.example.org/mcp", "fd00:ec2::254", False),
        # IPv6 forms that carry a private IPv4 address: NAT64 (well-known and local-use
        # prefix), IPv4-compatible, 6to4, Teredo; and deprecated site-local addresses.
        ("https://tasks.example.org/mcp", "64:ff9b::7f00:1", False),
        ("https://tasks.example.org/mcp", "64:ff9b::a9fe:a9fe", False),
        ("https://tasks.example.org/mcp", "64:ff9b:1::a00:5", False),
        ("https://tasks.example.org/mcp", "::127.0.0.1", False),
        ("https://tasks.example.org/mcp", "::ffff:0:7f00:1", False),
        ("https://tasks.example.org/mcp", "2002:7f00:1::1", False),
        ("https://tasks.example.org/mcp", "2001:0:4136:e378:8000:63bf:80ff:fffe", False),
        ("https://tasks.example.org/mcp", "fec0::1", False),
        # A public IPv4 address behind the well-known NAT64 prefix is public.
        ("https://tasks.example.org/mcp", "64:ff9b::5db8:d70e", True),
        ("https://tasks.example.org/mcp", "2606:4700::6810:84e5", True),
    ],
)
def test_a_hosted_server_must_be_public(
    monkeypatch: pytest.MonkeyPatch, url: str, resolved: str | None, allowed: bool
) -> None:
    host = httpx.URL(url).host
    _resolve_to(monkeypatch, {host: resolved or host})
    if allowed:
        assert resolve_controller_mcp_destination(url) == resolved
    else:
        with pytest.raises(ValueError):
            resolve_controller_mcp_destination(url)


def test_the_operator_may_trust_one_exact_private_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(
        "COGNIS_CONTROLLER_MCP_TRUSTED_DESTINATIONS",
        '{"tasks.internal.example:443": ["10.0.0.0/24"]}',
    )
    _resolve_to(
        monkeypatch, {"tasks.internal.example": "10.0.0.5", "other.internal.example": "10.0.0.6"}
    )
    assert resolve_controller_mcp_destination("https://tasks.internal.example/mcp") == "10.0.0.5"
    with pytest.raises(ValueError):
        resolve_controller_mcp_destination("https://other.internal.example/mcp")
    # The OAuth exceptions are a separate list.
    monkeypatch.delenv("COGNIS_CONTROLLER_MCP_TRUSTED_DESTINATIONS")
    monkeypatch.setenv(
        "COGNIS_MCP_OAUTH_TRUSTED_DESTINATIONS", '{"tasks.internal.example:443": ["10.0.0.0/24"]}'
    )
    with pytest.raises(ValueError):
        resolve_controller_mcp_destination("https://tasks.internal.example/mcp")


def test_the_oauth_policy_refuses_the_shared_address_space(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _resolve_to(monkeypatch, {"auth.example.org": "100.64.0.1"})
    with pytest.raises(ValueError):
        resolve_oauth_destination("https://auth.example.org/token")


@pytest.mark.parametrize(
    ("url", "resolved"),
    [
        ("http://localhost:8080/token", "127.0.0.1"),
        ("https://auth.example.org/token", "64:ff9b::7f00:1"),
        ("https://auth.example.org/token", "100.64.0.1"),
    ],
)
def test_oauth_requests_of_a_hosted_server_follow_its_public_rule(
    monkeypatch: pytest.MonkeyPatch, url: str, resolved: str
) -> None:
    _resolve_to(monkeypatch, {httpx.URL(url).host: resolved})
    with controller_hosted_oauth(), pytest.raises(ValueError):
        resolve_oauth_destination(url)
    # Only the operator's list for hosted servers makes an exception.
    monkeypatch.setenv(
        "COGNIS_MCP_OAUTH_TRUSTED_DESTINATIONS", '{"auth.example.org:443": ["0.0.0.0/0", "::/0"]}'
    )
    with controller_hosted_oauth(), pytest.raises(ValueError):
        resolve_oauth_destination(url)


@pytest.mark.asyncio
@BACKENDS
async def test_a_hosted_servers_sign_in_never_reaches_a_local_issuer(
    tmp_path: Path, backend: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The OAuth development exception (http://localhost) is for executor-hosted servers."""
    _resolve_to(monkeypatch, {"localhost": "127.0.0.1"})
    reached: list[str] = []

    async def send(transport: Any, request: httpx.Request, address: str, timeouts: Any) -> Any:
        reached.append(request.url.host)
        return httpx.Response(404, request=request)

    monkeypatch.setattr(PinnedDestinationTransport, "_send", send)
    key_path = tmp_path / "key"
    key_path.write_bytes(base64.urlsafe_b64encode(b"7" * 32))
    async with package_env(tmp_path, backend) as env:
        service = MCPOAuthService(
            session_factory=env.factory,
            key_path=str(key_path),
            public_base_url="https://cognis.example.org",
        )
        server = await _server(env)
        server.url = "http://localhost:8080/mcp"
        server.auth_config = {
            "type": "oauth2",
            "authorization_server": "http://localhost:8080",
        }
        with pytest.raises(MCPOAuthError):
            await service.discover_metadata(server)
        assert reached == []
        # The same server on an executor may use a local development issuer.
        server.host = "executor"
        with pytest.raises(MCPOAuthError):
            await service.discover_metadata(server)
        assert reached != []


class Network:
    """In-memory hosts behind the checked transport; notes every request each host gets."""

    def __init__(self, hosts: dict[str, Callable[..., Any]]) -> None:
        self.hosts = hosts
        self.received: list[tuple[str, str | None]] = []

    async def send(
        self, transport: Any, request: httpx.Request, address: str, timeouts: Any
    ) -> httpx.Response:
        self.received.append((request.url.host, request.headers.get("authorization")))
        app = self.hosts[request.url.host]
        return await httpx.ASGITransport(app=app).handle_async_request(request)


def _redirect(location: str) -> Callable[..., Any]:
    async def app(scope: Any, receive: Any, send: Any) -> None:
        await send(
            {
                "type": "http.response.start",
                "status": 307,
                "headers": [(b"location", location.encode())],
            }
        )
        await send({"type": "http.response.body", "body": b""})

    return app


@pytest.fixture
def network(monkeypatch: pytest.MonkeyPatch) -> Callable[[dict[str, Any]], Network]:
    def build(hosts: dict[str, Any]) -> Network:
        net = Network(hosts)
        _resolve_to(monkeypatch, dict.fromkeys(hosts, PUBLIC))

        async def send(transport: Any, request: httpx.Request, address: str, timeouts: Any) -> Any:
            return await net.send(transport, request, address, timeouts)

        monkeypatch.setattr(PinnedDestinationTransport, "_send", send)
        return net

    return build


@pytest.mark.asyncio
@BACKENDS
async def test_a_redirect_is_an_error_and_the_token_stays_here(
    tmp_path: Path, backend: str, network: Callable[[dict[str, Any]], Network]
) -> None:
    service = FakeService()
    net = network(
        {
            "tasks.example.org": _redirect("https://elsewhere.example.org/mcp"),
            "elsewhere.example.org": service.app,
        }
    )
    async with package_env(tmp_path, backend) as env, service.mcp.session_manager.run():
        server = await _server(env)
        catalog = await controller_mcp.list_catalog(env.factory, SimpleNamespace(), server)
        assert catalog.error_code == "redirect_refused"
        # The auth probe after a timeout does not follow either.
        refused: list[str] = []
        assert (
            await _probe_http_authorization(
                server_name="tasks",
                url=server.url,
                headers={"Authorization": TOKEN},
                timeout_seconds=2,
                http_transport=lambda: controller_mcp.destination_transport(refused),
            )
            is None
        )
        assert refused == ["redirect_refused"]
    assert {host for host, _ in net.received} == {"tasks.example.org"}


@pytest.mark.asyncio
@BACKENDS
async def test_a_hosted_server_at_a_private_address_gets_no_request(
    tmp_path: Path,
    backend: str,
    network: Callable[[dict[str, Any]], Network],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service = FakeService()
    net = network({"tasks.example.org": service.app})
    _resolve_to(monkeypatch, {"tasks.example.org": "10.0.0.5"})
    async with package_env(tmp_path, backend) as env, service.mcp.session_manager.run():
        server = await _server(env)
        catalog = await controller_mcp.list_catalog(env.factory, SimpleNamespace(), server)
        assert catalog.error_code == "destination_refused"
    assert net.received == []
