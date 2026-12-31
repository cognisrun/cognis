"""The OAuth client secret of an MCP server is read when a provider asks for it, never stored."""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs, unquote_plus, urlsplit

import httpx
import pytest
from sqlalchemy import select, update

from cognis.core.mcp_oauth import MCPClientSecretError, MCPOAuthError, MCPOAuthService
from cognis.core.value_references import ValueReferenceResolver
from cognis.ownership import SYSTEM_USER_EMAIL
from cognis.store.models import MCPOAuthTokenRow, MCPOAuthTransactionRow, MCPServerRow, User
from tests.unit.mcp_vault_env import (  # noqa: F401
    ALICE,
    Env,
    backend_fixture,
    env_fixture,
)

pytestmark = pytest.mark.asyncio

ISSUER = "http://127.0.0.1:8099"


class Provider:
    """An authorization server that accepts only its current client secret."""

    def __init__(self, auth_methods: list[str]) -> None:
        self.auth_methods = auth_methods
        self.secret = "first-key"
        self.token_requests: list[tuple[str, str | None]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.startswith("/.well-known/"):
            return httpx.Response(
                200,
                json={
                    "issuer": ISSUER,
                    "authorization_endpoint": f"{ISSUER}/authorize",
                    "token_endpoint": f"{ISSUER}/token",
                    "device_authorization_endpoint": f"{ISSUER}/device",
                    "code_challenge_methods_supported": ["S256"],
                    "token_endpoint_auth_methods_supported": self.auth_methods,
                },
            )
        if request.url.path == "/device":
            return httpx.Response(
                200,
                json={
                    "device_code": "device",
                    "user_code": "USER",
                    "verification_uri": f"{ISSUER}/verify",
                    "interval": 1,
                },
            )
        assert request.url.path == "/token"
        form = {key: values[0] for key, values in parse_qs(request.content.decode()).items()}
        secret = form.get("client_secret")
        method = "client_secret_post"
        if (header := request.headers.get("authorization")) is not None:
            assert secret is None
            method = "client_secret_basic"
            client_id, secret = (
                unquote_plus(part)
                for part in base64.b64decode(header.removeprefix("Basic ")).decode().split(":")
            )
            assert client_id == "cognis"
        self.token_requests.append((method, secret))
        if secret != self.secret:
            return httpx.Response(401, json={"error": "invalid_client"})
        return httpx.Response(
            200,
            json={
                "access_token": f"access-{len(self.token_requests)}",
                "refresh_token": "refresh",
                "token_type": "Bearer",
                "expires_in": 3600,
            },
        )


@pytest.fixture
def service(env: Env, monkeypatch: pytest.MonkeyPatch) -> Callable[..., Any]:
    def build(*auth_methods: str) -> tuple[Provider, MCPOAuthService]:
        provider = Provider(list(auth_methods or ("client_secret_post",)))
        monkeypatch.setattr(
            "cognis.core.mcp_oauth.OAuthDestinationTransport",
            lambda: httpx.MockTransport(provider.handler),
        )
        return provider, MCPOAuthService(
            session_factory=env.session_factory,
            key_path=env.key_path,
            public_base_url="https://cognis.example.org",
            value_resolver=lambda: ValueReferenceResolver(
                secrets=env.secrets, credentials=env.credentials
            ),
        )

    return build


async def _oauth_server(env: Env, reference: str, **values: Any) -> None:
    await env.server(
        **{
            "transport": "streamable_http",
            "url": "https://mcp.example.org/mcp",
            "auth_config": {
                "type": "oauth2",
                "issuer": ISSUER,
                "scopes": ["read"],
                "client_id": "cognis",
                "client_secret_ref": reference,
            },
            **values,
        }
    )


async def _start(service: MCPOAuthService) -> str:
    started = await service.start_authorization(user_email=ALICE, server_id="mcp-1")
    return parse_qs(urlsplit(started.authorization_url).query)["state"][0]


async def _stored_payloads(env: Env, service: MCPOAuthService) -> str:
    async with env.session_factory() as session:
        rows = [
            *(await session.execute(select(MCPOAuthTransactionRow))).scalars(),
            *(await session.execute(select(MCPOAuthTokenRow))).scalars(),
        ]
    return str([service._decrypt(row.encrypted_payload) for row in rows])


@pytest.mark.parametrize("method", ["client_secret_post", "client_secret_basic"])
async def test_the_secret_comes_from_the_vault_at_every_step(
    env: Env, service: Any, method: str
) -> None:
    item_id = env.vault_item()
    await env.link(item_id)
    await _oauth_server(env, "$credential:weather.password")
    provider, oauth = service(method)

    state = await _start(oauth)
    assert await env.viewed() == []  # only read: no provider got it yet
    await oauth.complete_callback(state=state, code="code")

    assert provider.token_requests == [(method, "first-key")]
    assert await env.viewed() == [item_id]
    # A copy would outlive the item it came from.
    assert "first-key" not in await _stored_payloads(env, oauth)

    env.rotate(item_id, "second-key")
    provider.secret = "second-key"
    await oauth.refresh_token_for_server_id(user_email=ALICE, server_id="mcp-1", force=True)

    assert provider.token_requests[-1] == (method, "second-key")
    assert "second-key" not in await _stored_payloads(env, oauth)


async def test_an_unavailable_secret_never_costs_the_user_a_new_sign_in(
    env: Env, service: Any
) -> None:
    await env.builtin("first-key")
    await _oauth_server(env, "$credential:weather.token")
    provider, oauth = service()
    state = await _start(oauth)

    await env.credentials.revoke_credential("weather", ALICE)
    with pytest.raises(MCPOAuthError) as during_callback:
        await oauth.complete_callback(state=state, code="code")
    assert (during_callback.value.reason, during_callback.value.retryable) == (
        "value_inactive",
        True,
    )
    assert provider.token_requests == []

    # The same callback works once the value is back.
    await env.builtin("first-key")
    await oauth.complete_callback(state=state, code="code")

    await env.credentials.revoke_credential("weather", ALICE)
    with pytest.raises(MCPOAuthError) as during_refresh:
        await oauth.refresh_token_for_server_id(user_email=ALICE, server_id="mcp-1", force=True)
    assert during_refresh.value.retryable
    assert not during_refresh.value.authorization_required
    async with env.session_factory() as session:
        [token] = (await session.execute(select(MCPOAuthTokenRow))).scalars()
    assert token.status == "active"
    assert len(provider.token_requests) == 1


async def _configure(env: Env, **auth: Any) -> None:
    async with env.session_factory() as session:
        server = await env.server_row()
        await session.execute(
            update(MCPServerRow).values(auth_config={**server.auth_config, **auth})
        )
        await session.commit()


async def test_a_secret_for_another_provider_never_goes_to_the_earlier_one(
    env: Env, service: Any
) -> None:
    await env.builtin("first-key")
    await env.builtin("key-of-the-new-provider", "other")
    await _oauth_server(env, "$credential:weather.token")
    provider, oauth = service()
    moved = {"issuer": "http://127.0.0.1:8098", "client_secret_ref": "$credential:other.token"}
    state = await _start(oauth)

    await _configure(env, **moved)
    with pytest.raises(MCPOAuthError) as during_callback:
        await oauth.complete_callback(state=state, code="code")
    assert during_callback.value.reason == "oauth_settings_changed"

    await _configure(env, issuer=ISSUER, client_secret_ref="$credential:weather.token")
    await oauth.complete_callback(state=state, code="code")
    await _configure(env, **moved)
    with pytest.raises(MCPOAuthError) as during_refresh:
        await oauth.refresh_token_for_server_id(user_email=ALICE, server_id="mcp-1", force=True)
    assert during_refresh.value.authorization_required
    assert [secret for _, secret in provider.token_requests] == ["first-key"]


@pytest.mark.parametrize("client_id", ["cognis", "another-client"])
async def test_a_device_sign_in_ends_when_its_provider_is_replaced(
    env: Env, service: Any, client_id: str
) -> None:
    await env.builtin("first-key")
    await _oauth_server(env, "$credential:weather.token")
    await _configure(env, flow="device_code")
    provider, oauth = service()
    started = await oauth.start_authorization(user_email=ALICE, server_id="mcp-1")
    await _configure(env, issuer="http://127.0.0.1:8098", client_id=client_id)

    await asyncio.wait_for(oauth._device_poll_tasks[started.transaction_id], 20)

    async with env.session_factory() as session:
        row = await session.get(MCPOAuthTransactionRow, started.transaction_id)
    assert (row.status, row.error_code) == ("failed", "oauth_settings_changed")
    assert provider.token_requests == []


async def test_the_secret_can_move_to_the_vault_without_a_new_sign_in(
    env: Env, service: Any
) -> None:
    await env.builtin("first-key", "built-in")
    await _oauth_server(env, "$credential:built-in.token")
    provider, oauth = service()
    await oauth.complete_callback(state=await _start(oauth), code="code")

    await env.link(env.vault_item())
    await _configure(env, client_secret_ref="$credential:weather.password")
    await oauth.refresh_token_for_server_id(user_email=ALICE, server_id="mcp-1", force=True)

    assert [secret for _, secret in provider.token_requests] == ["first-key", "first-key"]


async def test_a_code_from_an_executor_waits_for_a_vault_that_is_away(
    service: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("cognis.core.mcp_oauth._CLIENT_SECRET_RETRY_SECONDS", (0.0, 0.0))
    _, oauth = service()
    outcomes: list[Any] = []

    async def complete(**_: Any) -> str:
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return str(outcome)

    monkeypatch.setattr(oauth, "complete_callback", complete)
    delivery = {"executor_id": "e", "listener_id": "l", "redirect_uri": "r", "state": "s"}

    def away(transient: bool) -> MCPClientSecretError:
        return MCPClientSecretError("away", reason="value_vault_unavailable", transient=transient)

    outcomes[:] = [away(True), away(True), "done"]
    assert await oauth.complete_loopback_callback(**delivery, code="c") == "done"
    for failures in ([away(True)] * 3, [away(False)]):
        outcomes[:] = failures
        with pytest.raises(MCPClientSecretError):
            await oauth.complete_loopback_callback(**delivery, code="c")
        assert outcomes == []


async def test_a_wrong_callback_reads_no_secret(env: Env, service: Any) -> None:
    item_id = env.vault_item()
    await env.link(item_id)
    await _oauth_server(env, "$credential:weather.password")
    _, oauth = service()
    state = await _start(oauth)
    forged = base64.urlsafe_b64encode(
        base64.urlsafe_b64decode(state + "===").replace(b'"s"', b'"x"')
    ).decode()
    env.clock[0] += 60
    calls = env.vault.api_calls

    with pytest.raises(MCPOAuthError, match="Invalid OAuth transaction"):
        await oauth.complete_callback(state=forged, code="code")

    assert env.vault.api_calls == calls


@pytest.mark.parametrize("role", ["user", "admin"])
async def test_a_personal_server_never_sends_a_system_secret(
    env: Env, service: Any, role: str
) -> None:
    await env.secrets.set_secret("oauth", "first-key", SYSTEM_USER_EMAIL, scope="system")
    async with env.session_factory() as session:
        await session.execute(update(User).where(User.email == ALICE).values(role=role))
        await session.commit()
    provider, oauth = service()
    await _oauth_server(env, "$secret:oauth")

    with pytest.raises(MCPOAuthError) as refused:
        await _start(oauth)

    assert refused.value.reason == "value_system_secret"
    assert "oauth" in str(refused.value)
    assert "Store your own secret" in str(refused.value)
    assert "first-key" not in str(refused.value)
    assert provider.token_requests == []

    await env.secrets.set_secret("oauth", "own-key", ALICE)
    provider.secret = "own-key"
    await oauth.complete_callback(state=await _start(oauth), code="code")
    assert provider.token_requests == [("client_secret_post", "own-key")]


async def test_a_shared_server_uses_only_a_system_secret(env: Env, service: Any) -> None:
    await env.secrets.set_secret("oauth", "first-key", SYSTEM_USER_EMAIL, scope="system")
    await env.secrets.set_secret("personal", "personal-value", ALICE)
    await env.builtin("personal-value")
    provider, oauth = service()
    await _oauth_server(env, "$secret:oauth", owner_email=SYSTEM_USER_EMAIL, shared=True)

    await oauth.complete_callback(state=await _start(oauth), code="code")
    assert provider.token_requests == [("client_secret_post", "first-key")]

    for reference in ("$credential:weather.token", "$secret:personal"):
        await _configure(env, client_secret_ref=reference)
        with pytest.raises(MCPOAuthError) as caught:
            await _start(oauth)
        assert caught.value.reason in {"mcp_reference_shared_server", "value_not_found"}
