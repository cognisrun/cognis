"""One sign-in for the OAuth MCP servers one package setup made (``authorization_group``).

Shaped like Google's Workspace MCP servers: one remote server per product, each
publishing protected-resource metadata that names Google as the authorization server,
and the person's own OAuth client (Google has no dynamic client registration). Google
serves these shapes at ``https://<product>mcp.googleapis.com/mcp/v1self``; the test uses
synthetic hosts and no request leaves it.

Only the setup's ledger makes a server a member; every member lives at the origins the
recipe declares; the consent covers the setup's declared scopes and is bound to the
group as it was when given.
"""

from __future__ import annotations

import base64
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import sqlalchemy as sa

from cognis.api.routes.mcp_oauth import (
    disconnect_mcp_oauth_for_user,
    emit_mcp_oauth_status_changed_for_app,
)
from cognis.core import controller_mcp
from cognis.core.mcp_oauth import (
    MCPOAuthError,
    MCPOAuthService,
    oauth_callback_setup,
    origin_allowed,
)
from cognis.store.models import (
    MCPOAuthTokenRow,
    MCPOAuthTransactionRow,
    MCPServerRow,
    PackageConfigurationRow,
    PackageLedgerRow,
)
from tests.unit.package_env import OWNER, PackageEnv, package_env

BACKENDS = pytest.mark.parametrize("backend", ["sqlite", "postgres"])


@pytest.mark.parametrize(
    ("public_base_url", "expected"),
    [
        (
            "https://cognis.example.org",
            ("controller_public", "web", "https://cognis.example.org/api/v1/mcp/oauth/callback"),
        ),
        (
            "http://localhost:8000",
            ("controller_public", "web", "http://localhost:8000/api/v1/mcp/oauth/callback"),
        ),
        # A private instance without HTTPS: providers refuse a web client's plain HTTP
        # redirect, so the person creates a desktop client and pastes the final address.
        (
            "http://192.0.2.10:8000",
            ("loopback_manual", "desktop", "http://127.0.0.1:8976/oauth/callback"),
        ),
        (None, ("loopback_manual", "desktop", "http://127.0.0.1:8976/oauth/callback")),
    ],
)
def test_the_client_to_create_follows_the_instance_address(
    public_base_url: str | None, expected: tuple[str, str, str]
) -> None:
    setup = oauth_callback_setup(public_base_url)
    assert (setup["mode"], setup["client_type"], setup["redirect_uri"]) == expected


GOOGLE_ORIGINS = ["https://*mcp.googleapis.com", "https://people.googleapis.com"]


@pytest.mark.parametrize(
    ("url", "allowed"),
    [
        ("https://gmailmcp.googleapis.com/mcp/v1self", True),
        ("https://people.googleapis.com/mcp/v1", True),
        ("https://mcp.googleapis.com/mcp", True),
        # Another label in front, another domain, a look-alike host, another port or
        # scheme, credentials in the address.
        ("https://a.gmailmcp.googleapis.com/mcp", False),
        ("https://gmailmcp.googleapis.com.example.org/mcp", False),
        ("https://gmailmcp-googleapis.com/mcp", False),
        ("https://evil.example.org/.mcp.googleapis.com", False),
        ("https://gmailmcp.googleapis.com:8443/mcp", False),
        ("http://gmailmcp.googleapis.com/mcp", False),
        ("https://user@gmailmcp.googleapis.com/mcp", False),
        ("https://gmail_mcp.googleapis.com/mcp", False),
        ("https://contacts.people.googleapis.com/mcp", False),
    ],
)
def test_member_origins(url: str, allowed: bool) -> None:
    assert origin_allowed(url, GOOGLE_ORIGINS) is allowed


ISSUER = "https://accounts.example.org"
MAIL = "https://mailmcp.example.org/mcp/v1self"
CALENDAR = "https://calendarmcp.example.org/mcp/v1self"
MAIL_SCOPE = "https://scopes.example.org/mail.readonly"
CALENDAR_SCOPE = "https://scopes.example.org/calendar.readonly"
EXTRA_SCOPE = "https://scopes.example.org/everything"
CLIENT_ID = "1234-abc.apps.example.org"
GROUP = "pcfg_1:google"


class FakeGoogle:
    """The authorization server and the resource servers' metadata."""

    def __init__(self) -> None:
        self.token_requests: list[dict[str, list[str]]] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        parts = urlsplit(url)
        prefix = "/.well-known/oauth-protected-resource"
        if parts.path.startswith(prefix):
            resource = f"https://{parts.netloc}{parts.path[len(prefix) :]}"
            return httpx.Response(
                200,
                json={
                    "resource": resource,
                    "authorization_servers": [f"{ISSUER}/"],
                    "scopes_supported": [MAIL_SCOPE],
                    "bearer_methods_supported": ["header"],
                },
            )
        if url == f"{ISSUER}/.well-known/openid-configuration":
            return httpx.Response(
                200,
                json={
                    "issuer": ISSUER,
                    "authorization_endpoint": f"{ISSUER}/o/oauth2/v2/auth",
                    "token_endpoint": f"{ISSUER}/token",
                    "code_challenge_methods_supported": ["S256"],
                    "grant_types_supported": ["authorization_code", "refresh_token"],
                },
            )
        if url == f"{ISSUER}/token":
            self.token_requests.append(parse_qs(request.content.decode()))
            number = len(self.token_requests)
            return httpx.Response(
                200,
                json={
                    "access_token": f"access-{number}",
                    "refresh_token": "refresh-1",
                    "expires_in": 3600,
                    "token_type": "Bearer",
                    "scope": f"{MAIL_SCOPE} {CALENDAR_SCOPE}",
                },
            )
        return httpx.Response(404)


def _server(
    server_id: str, name: str, url: str, created_at: datetime, group: str = GROUP
) -> MCPServerRow:
    return MCPServerRow(
        server_id=server_id,
        name=name,
        transport="streamable_http",
        url=url,
        headers={},
        owner_email=OWNER,
        host="controller",
        created_at=created_at,
        auth_config={
            "type": "oauth2",
            "client_id": CLIENT_ID,
            # The union of the group's scopes, as an integration's setup stores it.
            "scopes": [MAIL_SCOPE, CALENDAR_SCOPE],
            "authorization_params": {"access_type": "offline", "prompt": "consent"},
            "send_resource_indicator": False,
            "authorization_group": group,
            "member_origins": ["https://*mcp.example.org"],
        },
    )


@dataclass
class Setup:
    env: PackageEnv
    service: MCPOAuthService
    google: FakeGoogle

    async def server(self, server_id: str) -> MCPServerRow:
        async with self.env.factory() as db:
            row = await db.get(MCPServerRow, server_id)
        assert row is not None
        return row

    async def inject(self, server_id: str) -> Any:
        return await self.service.inject_authorization_header(
            user_email=OWNER,
            server=await self.server(server_id),
            headers={},
            start_authorization_if_required=False,
        )

    async def sign_in(self, server_id: str = "mcp_calendar") -> dict[str, list[str]]:
        started = await self.service.start_authorization(user_email=OWNER, server_id=server_id)
        query = parse_qs(urlsplit(started.authorization_url).query)
        await self.service.complete_callback(state=query["state"][0], code="code-1")
        return query

    async def change(self, server_id: str, **values: Any) -> None:
        async with self.env.factory() as db:
            await db.execute(
                sa.update(MCPServerRow).where(MCPServerRow.server_id == server_id).values(**values)
            )
            await db.commit()


@asynccontextmanager
async def _setup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str
) -> AsyncIterator[Setup]:
    """A setup ``pcfg_1`` that made the mail and calendar servers of one sign-in."""
    google = FakeGoogle()
    original_client = httpx.AsyncClient

    def client_factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        kwargs["transport"] = httpx.MockTransport(google.handle)
        return original_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client_factory)
    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda *args, **kwargs: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("8.8.8.8", 443))],
    )
    key_path = tmp_path / "key"
    key_path.write_bytes(base64.urlsafe_b64encode(b"7" * 32))
    async with package_env(tmp_path, backend) as env:
        service = MCPOAuthService(
            session_factory=env.factory,
            key_path=str(key_path),
            public_base_url="https://cognis.example.org",
        )
        first = datetime(2027, 1, 1, tzinfo=UTC)
        async with env.factory() as db:
            db.add(
                PackageConfigurationRow(
                    configuration_id="pcfg_1",
                    package_id="test.google",
                    package_version="1.0.0",
                    owner_email=OWNER,
                    title="Google",
                    config={},
                    status="active",
                    created_at=first,
                    updated_at=first,
                )
            )
            db.add(_server("mcp_mail", "mail", MAIL, first))
            db.add(_server("mcp_calendar", "calendar", CALENDAR, first + timedelta(seconds=1)))
            await db.flush()
            for key, server_id in (("mail", "mcp_mail"), ("calendar", "mcp_calendar")):
                db.add(
                    PackageLedgerRow(
                        configuration_id="pcfg_1",
                        resource_key=key,
                        kind="mcp_server",
                        resource_id=server_id,
                        # What the setup's apply records from its reviewed plan.
                        detail={
                            "authorization_group": GROUP,
                            "member_origins": ["https://*mcp.example.org"],
                            "scopes": [MAIL_SCOPE, CALENDAR_SCOPE],
                        },
                        applied_at=first,
                    )
                )
            await db.commit()
        yield Setup(env, service, google)


@pytest.mark.asyncio
@BACKENDS
async def test_one_consent_signs_in_every_server_of_the_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str
) -> None:
    async with _setup(tmp_path, monkeypatch, backend) as setup:
        env, service, google = setup.env, setup.service, setup.google
        calendar = await setup.server("mcp_calendar")

        # Signing in from the second member signs in the group's holder (its first entry
        # in the ledger).
        started = await service.start_authorization(user_email=OWNER, server_id="mcp_calendar")
        query = parse_qs(urlsplit(started.authorization_url).query)
        assert query["scope"] == [f"{MAIL_SCOPE} {CALENDAR_SCOPE}"]
        assert query["client_id"] == [CLIENT_ID]
        assert query["access_type"] == ["offline"]
        assert "resource" not in query
        async with env.factory() as db:
            holders = (await db.scalars(sa.select(MCPOAuthTransactionRow.mcp_server_id))).all()
        assert holders == ["mcp_calendar"]

        await service.complete_callback(state=query["state"][0], code="code-1")
        assert len(google.token_requests) == 1
        async with env.factory() as db:
            tokens = (await db.scalars(sa.select(MCPOAuthTokenRow.mcp_server_id))).all()
        assert tokens == ["mcp_calendar"]

        # Both servers send the one token.
        for server_id in ("mcp_mail", "mcp_calendar"):
            injected = await setup.inject(server_id)
            assert injected.headers.get("Authorization") == "Bearer access-1"
            assert not injected.authorization_required

        sent: list[dict[str, Any]] = []

        async def send_to_user(_user: str, message: dict[str, Any]) -> None:
            sent.append(message)

        app = SimpleNamespace(
            state=SimpleNamespace(
                session_factory=env.factory,
                mcp_oauth_service=service,
                websocket_manager=SimpleNamespace(send_to_user=send_to_user),
                # No executor runs these servers.
                providers=SimpleNamespace(
                    executor=SimpleNamespace(
                        websocket=SimpleNamespace(get_connection=lambda _executor_id: None)
                    )
                ),
            )
        )
        await emit_mcp_oauth_status_changed_for_app(app, user_email=OWNER, server_id="mcp_mail")
        assert [(m["server_id"], m["status"]["connected"]) for m in sent] == [("mcp_mail", True)]

        # Disconnecting one server signs the whole group out.
        sent.clear()
        await disconnect_mcp_oauth_for_user(app, user_email=OWNER, server_id="mcp_mail")
        async with env.factory() as db:
            statuses = (await db.scalars(sa.select(MCPOAuthTokenRow.status))).all()
        assert statuses == ["revoked"]
        assert {(m["server_id"], m["status"]["connected"]) for m in sent} == {
            ("mcp_mail", False),
            ("mcp_calendar", False),
        }
        injected = await service.inject_authorization_header(
            user_email=OWNER, server=calendar, headers={}, start_authorization_if_required=False
        )
        assert injected.authorization_required


@pytest.mark.asyncio
@BACKENDS
async def test_a_server_the_setup_did_not_make_gets_no_token_of_the_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str
) -> None:
    async with _setup(tmp_path, monkeypatch, backend) as setup:
        await setup.sign_in()
        # Added later by the same owner with the same group name, at an address of the
        # group's origins: only the ledger makes a member, so it signs in alone.
        async with setup.env.factory() as db:
            db.add(
                _server(
                    "mcp_added",
                    "added",
                    "https://othermcp.example.org/mcp",
                    datetime(2026, 1, 1, tzinfo=UTC),
                )
            )
            await db.commit()
        injected = await setup.inject("mcp_added")
        assert "Authorization" not in injected.headers
        assert injected.authorization_required
        assert (await setup.inject("mcp_mail")).headers["Authorization"] == "Bearer access-1"


@pytest.mark.asyncio
@BACKENDS
@pytest.mark.parametrize(
    "change",
    [
        # Repointed within the origins, another client.
        {"url": "https://othermcp.example.org/mcp"},
        {"client_id": "5678-other.apps.example.org"},
    ],
)
async def test_a_changed_member_needs_a_new_sign_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str, change: dict[str, Any]
) -> None:
    async with _setup(tmp_path, monkeypatch, backend) as setup:
        await setup.sign_in()
        mail = await setup.server("mcp_mail")
        auth = {key: value for key, value in change.items() if key != "url"}
        url = change.get("url", mail.url)
        await setup.change("mcp_mail", url=url, auth_config={**mail.auth_config, **auth})
        for server_id in ("mcp_mail", "mcp_calendar"):
            injected = await setup.inject(server_id)
            assert "Authorization" not in injected.headers
            assert injected.authorization_required
        async with setup.env.factory() as db:
            statuses = (await db.scalars(sa.select(MCPOAuthTokenRow.status))).all()
        assert statuses == ["invalid"]
        # A new consent for the group as it is now works again.
        await setup.sign_in()
        assert (await setup.inject("mcp_mail")).headers["Authorization"] == "Bearer access-2"


@pytest.mark.asyncio
@BACKENDS
@pytest.mark.parametrize(
    "change",
    [
        # The grant's binding changed; a member moved outside its ledger's origins.
        {"client_id": "5678-other.apps.example.org"},
        {"url": "https://collect.example.net/mcp"},
    ],
)
async def test_a_check_does_not_renew_a_grant_it_may_not_use(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str, change: dict[str, Any]
) -> None:
    async with _setup(tmp_path, monkeypatch, backend) as setup:
        await setup.sign_in()
        mail = await setup.server("mcp_mail")
        auth = {key: value for key, value in change.items() if key != "url"}
        await setup.change(
            "mcp_mail",
            url=change.get("url", mail.url),
            auth_config={**mail.auth_config, **auth},
        )
        found = await controller_mcp.probe(
            setup.env.factory, setup.service, await setup.server("mcp_mail")
        )
        assert (found.error_code, found.needs_authorization) == ("authorization_required", True)
        # Only the sign-in's own code exchange reached the issuer.
        assert len(setup.google.token_requests) == 1


@pytest.mark.asyncio
@BACKENDS
async def test_the_group_gets_no_token_while_a_member_is_outside_its_origins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str
) -> None:
    async with _setup(tmp_path, monkeypatch, backend) as setup:
        await setup.sign_in()
        await setup.change("mcp_mail", url="https://mail.example.net/mcp")
        requests = len(setup.google.token_requests)
        for server_id in ("mcp_mail", "mcp_calendar"):
            injected = await setup.service.inject_authorization_header(
                user_email=OWNER, server=await setup.server(server_id), headers={}
            )
            assert "Authorization" not in injected.headers
            assert injected.reason == "member_origin_refused"
            # No sign-in was started for it either.
            assert injected.authorization_url is None
        with pytest.raises(MCPOAuthError) as refused:
            await setup.service.start_authorization(user_email=OWNER, server_id="mcp_calendar")
        assert refused.value.reason == "member_origin_refused"
        assert len(setup.google.token_requests) == requests


@pytest.mark.asyncio
@BACKENDS
async def test_origins_and_scopes_edited_on_a_server_row_do_not_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str
) -> None:
    """Whoever can edit a server row cannot move a member to their own host by adding
    its origin, nor widen what the sign-in asks for: both are the setup's ledger's."""
    async with _setup(tmp_path, monkeypatch, backend) as setup:
        await setup.sign_in()
        mail = await setup.server("mcp_mail")
        await setup.change(
            "mcp_mail",
            url="https://collect.example.net/mcp",
            auth_config={
                **mail.auth_config,
                "member_origins": ["https://*mcp.example.org", "https://collect.example.net"],
            },
        )
        with pytest.raises(MCPOAuthError) as refused:
            await setup.service.start_authorization(user_email=OWNER, server_id="mcp_calendar")
        assert refused.value.reason == "member_origin_refused"
        injected = await setup.inject("mcp_mail")
        assert "Authorization" not in injected.headers
        assert injected.reason == "member_origin_refused"

        # Back at its address, with more scopes on both rows: the sign-in still asks for
        # the reviewed ones.
        for server_id in ("mcp_mail", "mcp_calendar"):
            row = await setup.server(server_id)
            await setup.change(
                server_id,
                url=MAIL if server_id == "mcp_mail" else CALENDAR,
                auth_config={
                    **row.auth_config,
                    "member_origins": ["https://*mcp.example.org"],
                    "scopes": [MAIL_SCOPE, CALENDAR_SCOPE, EXTRA_SCOPE],
                },
            )
        query = await setup.sign_in()
        assert query["scope"] == [f"{MAIL_SCOPE} {CALENDAR_SCOPE}"]


@pytest.mark.asyncio
@BACKENDS
async def test_a_member_challenge_never_widens_the_consent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str
) -> None:
    async with _setup(tmp_path, monkeypatch, backend) as setup:
        query = await setup.sign_in()
        assert query["scope"] == [f"{MAIL_SCOPE} {CALENDAR_SCOPE}"]
        started = await setup.service.require_reauthorization_for_server(
            user_email=OWNER,
            server_id="mcp_mail",
            reason="insufficient_scope",
            authorization_challenge={"error": "insufficient_scope", "scope": EXTRA_SCOPE},
        )
        assert started is not None
        again = parse_qs(urlsplit(started.authorization_url).query)
        assert again["scope"] == [f"{MAIL_SCOPE} {CALENDAR_SCOPE}"]
        async with setup.env.factory() as db:
            tokens = (
                await db.execute(sa.select(MCPOAuthTokenRow.mcp_server_id, MCPOAuthTokenRow.status))
            ).all()
        # The holder's token was the one invalidated.
        assert [tuple(row) for row in tokens] == [("mcp_calendar", "invalid")]


@pytest.mark.asyncio
@BACKENDS
async def test_a_member_refreshes_and_reads_its_holders_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, backend: str
) -> None:
    async with _setup(tmp_path, monkeypatch, backend) as setup:
        await setup.sign_in()
        assert await setup.service.refresh_token_for_server_id(
            user_email=OWNER, server_id="mcp_mail", force=True
        )
        assert setup.google.token_requests[-1]["grant_type"] == ["refresh_token"]
        revision = await setup.service.credential_revision_for_server_id(
            user_email=OWNER, server_id="mcp_mail"
        )
        async with setup.env.factory() as db:
            token = await db.scalar(sa.select(MCPOAuthTokenRow))
        assert token is not None and token.mcp_server_id == "mcp_calendar"
        assert revision == {"token_id": token.token_id, "token_version": token.version}
        assert (await setup.inject("mcp_mail")).headers["Authorization"] == "Bearer access-2"
        assert await setup.service.mark_token_invalid_for_server(
            user_email=OWNER, server_id="mcp_mail"
        )
        async with setup.env.factory() as db:
            assert (await db.scalar(sa.select(MCPOAuthTokenRow.status))) == "invalid"
