"""Sign in with Claude creates the subscription token of a Claude Code provider."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from cognis.api.app import create_app
from cognis.ownership import SYSTEM_USER_EMAIL
from cognis.providers.llm import anthropic_subscription
from cognis.providers.llm.credential_policy import ProviderCredentialError
from cognis.providers.llm.harness_contracts import HarnessRateLimitEvent
from cognis.store.models import Secret
from cognis.store.queries import create_llm_provider, create_user, get_llm_provider

ONE_YEAR = 365 * 24 * 60 * 60
TOKEN = "sk-ant-oat01-synthetic-sign-in"
ROUTES = "/api/v1/llm-providers"


def _provider(provider_id: str, *, secret_name: str = "", shared: bool = False) -> dict[str, Any]:
    return {
        "provider_id": provider_id,
        "display_name": provider_id,
        "location": "executor",
        "config": {
            "preset": "claude_code",
            "credential_kind": "subscription_token",
            "auth_config": {"mode": "secret", "secret_name": secret_name},
            "executor_labels": {"zone": "lab"},
            **({"scope": "system"} if shared else {}),
        },
    }


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Any:
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("COGNIS_HOST", "127.0.0.1")
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{tmp_path / 'cognis.db'}")
    with TestClient(create_app()) as test_client:
        app = test_client.app

        async def seed() -> None:
            async with app.state.session_factory() as session:  # type: ignore[attr-defined]
                for email, role in (
                    ("admin@example.com", "admin"),
                    ("bob@example.com", "user"),
                    ("eve@example.com", "viewer"),
                ):
                    await create_user(
                        session, email=email, name=role, password_hash="hash", role=role
                    )
                await session.commit()

        test_client.portal.call(seed)
        executor = {
            "executor_id": "lab-1",
            "name": "Lab",
            "executor_type": "websocket",
            "shared": True,
            "labels": {"zone": "lab"},
            "enabled_tools": [],
        }
        created = test_client.post("/api/v1/executors", json=executor, headers=_auth(app, "admin"))
        assert created.status_code == 201, created.text
        yield test_client


def _auth(app: Any, name: str) -> dict[str, str]:
    role = {"admin": "admin", "bob": "user", "eve": "viewer"}[name]
    token = app.state.auth_provider.sign_access_token(f"{name}@example.com", name, role)
    return {"Authorization": f"Bearer {token}"}


@dataclass
class Anthropic:
    """Anthropic's token and usage endpoints, and what they were asked."""

    token_requests: list[dict[str, Any]] = field(default_factory=list)
    usage_requests: list[str | None] = field(default_factory=list)
    granted: dict[str, Any] = field(
        default_factory=lambda: {"expires_in": ONE_YEAR, "scope": "user:inference user:profile"}
    )
    usage: httpx.Response = field(
        default_factory=lambda: httpx.Response(
            200,
            json={
                "five_hour": {"utilization": 41.0, "resets_at": "2099-01-01T05:00:00+00:00"},
                "seven_day": {"utilization": 78.0, "resets_at": "2099-01-07T00:00:00+00:00"},
            },
        )
    )


@pytest.fixture
def anthropic(monkeypatch: pytest.MonkeyPatch) -> Anthropic:
    endpoints = Anthropic()

    def handler(request: httpx.Request) -> httpx.Response:
        if str(request.url) == "https://api.anthropic.com/api/oauth/usage":
            endpoints.usage_requests.append(request.headers.get("authorization"))
            return endpoints.usage
        assert str(request.url) == "https://platform.claude.com/v1/oauth/token"
        endpoints.token_requests.append(json.loads(request.content))
        return httpx.Response(200, json={"access_token": TOKEN, **endpoints.granted})

    original = httpx.AsyncClient

    def client_factory(*args: Any, **kwargs: Any) -> httpx.AsyncClient:
        return original(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(anthropic_subscription.httpx, "AsyncClient", client_factory)
    return endpoints


@pytest.fixture
def token_endpoint(anthropic: Anthropic) -> list[dict[str, Any]]:
    """Anthropic's token endpoint, answering with a one-year token."""

    return anthropic.token_requests


def _credential(client: TestClient, provider_id: str) -> str | None:
    """The token the harness gets for ``provider_id``."""

    app: Any = client.app

    async def resolve() -> str | None:
        async with app.state.session_factory() as session:
            row = await get_llm_provider(session, provider_id)
        kwargs = await app.state.providers.llm._resolve_provider_kwargs(row)
        return kwargs.get("api_key")

    return client.portal.call(resolve)


def _secret_rows(client: TestClient, name: str) -> list[tuple[str, str]]:
    app: Any = client.app

    async def rows() -> list[tuple[str, str]]:
        async with app.state.session_factory() as session:
            found = await session.execute(
                select(Secret.user_email, Secret.scope).where(Secret.name == name)
            )
            return [(email, scope) for email, scope in found.all()]

    return client.portal.call(rows)


def test_sign_in_stores_a_one_year_inference_token_the_harness_uses(
    client: TestClient, token_endpoint: list[dict[str, Any]]
) -> None:
    app: Any = client.app
    bob = _auth(app, "bob")
    saved = client.post(ROUTES, json=_provider("bob-claude"), headers=bob)
    assert saved.status_code == 200, saved.text
    assert saved.json()["config"]["auth_config"] == {
        "mode": "secret",
        "secret_name": "claude_code_token_bob-claude",
    }
    route = f"{ROUTES}/bob-claude/oauth/anthropic"
    assert client.get(f"{route}/status", headers=bob).json()["status"] == "not_started"

    started = client.post(f"{route}/start", headers=bob)
    assert started.status_code == 200, started.text
    url = urlparse(started.json()["authorization_url"])
    query = parse_qs(url.query)
    assert f"{url.scheme}://{url.netloc}{url.path}" == "https://claude.ai/oauth/authorize"
    assert query["scope"] == ["user:inference user:profile"]
    assert query["code_challenge_method"] == ["S256"]

    before = time.time()
    completed = client.post(
        f"{route}/complete",
        json={"callback_input": f"synthetic-code#{query['state'][0]}"},
        headers=bob,
    )
    assert completed.status_code == 200, completed.text
    assert completed.json()["status"] == "authorized"

    [exchange] = token_endpoint
    assert exchange["grant_type"] == "authorization_code"
    assert exchange["code"] == "synthetic-code"
    assert exchange["state"] == query["state"][0]
    assert exchange["expires_in"] == ONE_YEAR

    assert _credential(client, "bob-claude") == TOKEN
    # Only the owner's own store holds it, never the instance's.
    assert _secret_rows(client, "claude_code_token_bob-claude") == [("bob@example.com", "user")]

    status = client.get(f"{route}/status", headers=bob).json()
    assert status["status"] == "authorized"
    assert before + ONE_YEAR <= status["token_expires_at"] <= time.time() + ONE_YEAR

    cleared = client.delete(route, headers=bob)
    assert cleared.json() == {"ok": True}
    assert client.get(f"{route}/status", headers=bob).json()["status"] == "not_started"
    with pytest.raises(ProviderCredentialError):
        _credential(client, "bob-claude")


def test_only_a_manager_of_the_provider_signs_in(
    client: TestClient, token_endpoint: list[dict[str, Any]]
) -> None:
    app: Any = client.app
    bob = _auth(app, "bob")
    assert client.post(ROUTES, json=_provider("bob-claude"), headers=bob).status_code == 200
    route = f"{ROUTES}/bob-claude/oauth/anthropic"
    state = parse_qs(
        urlparse(client.post(f"{route}/start", headers=bob).json()["authorization_url"]).query
    )["state"][0]

    for name in ("eve", "admin"):
        headers = _auth(app, name)
        assert client.post(f"{route}/start", headers=headers).status_code in {403, 404}
        refused = client.post(
            f"{route}/complete", json={"callback_input": f"code#{state}"}, headers=headers
        )
        assert refused.status_code in {403, 404}
        assert client.delete(route, headers=headers).status_code in {403, 404}

    assert token_endpoint == []
    assert _secret_rows(client, "claude_code_token_bob-claude") == []


def test_shared_provider_signs_in_for_the_instance_and_keeps_a_pasted_token(
    client: TestClient, token_endpoint: list[dict[str, Any]]
) -> None:
    app: Any = client.app
    admin = _auth(app, "admin")

    async def paste() -> None:
        await app.state.providers.secrets.set_secret(
            "pasted-setup-token", "sk-ant-oat01-pasted", SYSTEM_USER_EMAIL, scope="system"
        )

    client.portal.call(paste)
    shared = _provider("team-claude", secret_name="pasted-setup-token", shared=True)
    assert client.post(ROUTES, json=shared, headers=admin).status_code == 200
    route = f"{ROUTES}/team-claude/oauth/anthropic"
    for name in ("eve", "bob"):
        assert client.post(f"{route}/start", headers=_auth(app, name)).status_code == 403
    # A pasted token is not a sign-in, and removing the sign-in leaves it alone.
    assert client.get(f"{route}/status", headers=admin).json()["status"] == "not_started"
    client.delete(route, headers=admin)
    assert _credential(client, "team-claude") == "sk-ant-oat01-pasted"

    state = parse_qs(
        urlparse(client.post(f"{route}/start", headers=admin).json()["authorization_url"]).query
    )["state"][0]
    completed = client.post(
        f"{route}/complete", json={"callback_input": f"code#{state}"}, headers=admin
    )
    assert completed.status_code == 200, completed.text
    assert _credential(client, "team-claude") == TOKEN
    assert _secret_rows(client, "pasted-setup-token") == [(SYSTEM_USER_EMAIL, "system")]


def _start(client: TestClient, route: str, headers: dict[str, str]) -> str:
    started = client.post(f"{route}/start", headers=headers)
    assert started.status_code == 200, started.text
    return parse_qs(urlparse(started.json()["authorization_url"]).query)["state"][0]


def test_sign_in_writes_only_where_it_started(
    client: TestClient, token_endpoint: list[dict[str, Any]]
) -> None:
    app: Any = client.app
    bob = _auth(app, "bob")
    assert client.post(ROUTES, json=_provider("bob-claude"), headers=bob).status_code == 200
    route = f"{ROUTES}/bob-claude/oauth/anthropic"
    state = _start(client, route, bob)
    moved = _provider("bob-claude", secret_name="elsewhere")
    assert client.put(f"{ROUTES}/bob-claude", json=moved, headers=bob).status_code == 200

    refused = client.post(
        f"{route}/complete", json={"callback_input": f"code#{state}"}, headers=bob
    )
    assert refused.status_code >= 400
    assert token_endpoint == []
    assert _secret_rows(client, "elsewhere") == []
    assert _secret_rows(client, "claude_code_token_bob-claude") == []

    # Another sign-in's own store is never a target, by prefix or by a custom name.
    taken = _provider("bob-claude", secret_name="llm_oauth_anthropic_other")
    assert client.put(f"{ROUTES}/bob-claude", json=taken, headers=bob).status_code == 200
    assert client.post(f"{route}/start", headers=bob).status_code >= 400

    async def add_oauth_provider() -> None:
        async with app.state.session_factory() as session:
            await create_llm_provider(
                session,
                provider_id="bob-api",
                display_name="Bob API",
                location="executor",
                backend="litellm",
                owner_email="bob@example.com",
                config={
                    "preset": "anthropic",
                    "auth_config": {
                        "mode": "oauth",
                        "provider": "anthropic_subscription",
                        "token_secret_name": "bob-claude-cache",
                    },
                },
            )
            await session.commit()

    client.portal.call(add_oauth_provider)
    cache = _provider("bob-claude", secret_name="bob-claude-cache")
    assert client.put(f"{ROUTES}/bob-claude", json=cache, headers=bob).status_code == 200
    assert client.post(f"{route}/start", headers=bob).status_code >= 400


def test_sign_in_refuses_a_credential_another_provider_uses(
    client: TestClient, token_endpoint: list[dict[str, Any]]
) -> None:
    app: Any = client.app
    bob = _auth(app, "bob")
    for provider_id in ("one", "two"):
        created = client.post(ROUTES, json=_provider(provider_id), headers=bob)
        assert created.status_code == 200, created.text
    one, two = (f"{ROUTES}/{p}/oauth/anthropic" for p in ("one", "two"))
    state = _start(client, one, bob)
    signed_in = client.post(
        f"{one}/complete", json={"callback_input": f"code#{state}"}, headers=bob
    )
    assert signed_in.status_code == 200, signed_in.text

    shared = _provider("two", secret_name="claude_code_token_one")
    assert client.put(f"{ROUTES}/two", json=shared, headers=bob).status_code == 200
    refused = client.post(f"{two}/start", headers=bob)
    assert refused.status_code >= 400
    assert "'one'" in refused.text

    # Completing is refused too when the other provider picked the secret meanwhile.
    own = _provider("two", secret_name="bob-two")
    assert client.put(f"{ROUTES}/two", json=own, headers=bob).status_code == 200
    state = _start(client, two, bob)
    moved = _provider("one", secret_name="bob-two")
    assert client.put(f"{ROUTES}/one", json=moved, headers=bob).status_code == 200
    late = client.post(f"{two}/complete", json={"callback_input": f"code#{state}"}, headers=bob)
    assert late.status_code >= 400
    assert len(token_endpoint) == 1
    assert _secret_rows(client, "bob-two") == []
    back = _provider("one", secret_name="claude_code_token_one")
    assert client.put(f"{ROUTES}/one", json=back, headers=bob).status_code == 200
    assert _credential(client, "one") == TOKEN


def test_sign_in_refuses_the_token_cache_of_a_claude_subscription(client: TestClient) -> None:
    app: Any = client.app
    bob = _auth(app, "bob")
    subscription = {
        "provider_id": "bob-subscription",
        "display_name": "Bob subscription",
        "location": "controller",
        "config": {
            "preset": "anthropic",
            # The Anthropic sign-in accepts any spelling of the mode.
            "auth_config": {
                "mode": "OAuth",
                "provider": "anthropic_subscription",
                "token_secret_name": "bob-cache",
            },
        },
    }
    created = client.post(ROUTES, json=subscription, headers=bob)
    assert created.status_code == 200, created.text
    claude_code = _provider("bob-claude", secret_name="bob-cache")
    assert client.post(ROUTES, json=claude_code, headers=bob).status_code == 200
    refused = client.post(f"{ROUTES}/bob-claude/oauth/anthropic/start", headers=bob)
    assert refused.status_code >= 400
    assert "Bob subscription" in refused.text


def test_a_copy_of_the_token_is_not_a_sign_in(
    client: TestClient, token_endpoint: list[dict[str, Any]]
) -> None:
    app: Any = client.app
    bob = _auth(app, "bob")
    assert client.post(ROUTES, json=_provider("bob-claude"), headers=bob).status_code == 200
    route = f"{ROUTES}/bob-claude/oauth/anthropic"
    state = _start(client, route, bob)
    completed = client.post(
        f"{route}/complete", json={"callback_input": f"code#{state}"}, headers=bob
    )
    assert completed.status_code == 200, completed.text

    async def copy() -> None:
        await app.state.providers.secrets.set_secret("copy", TOKEN, "bob@example.com")

    client.portal.call(copy)
    moved = _provider("bob-claude", secret_name="copy")
    assert client.put(f"{ROUTES}/bob-claude", json=moved, headers=bob).status_code == 200
    assert client.get(f"{route}/status", headers=bob).json()["status"] == "not_started"
    client.delete(route, headers=bob)
    assert _credential(client, "bob-claude") == TOKEN


def test_sign_out_during_a_new_sign_in_removes_the_token(
    client: TestClient, token_endpoint: list[dict[str, Any]]
) -> None:
    app: Any = client.app
    bob = _auth(app, "bob")
    assert client.post(ROUTES, json=_provider("bob-claude"), headers=bob).status_code == 200
    route = f"{ROUTES}/bob-claude/oauth/anthropic"
    state = _start(client, route, bob)
    completed = client.post(
        f"{route}/complete", json={"callback_input": f"code#{state}"}, headers=bob
    )
    assert completed.status_code == 200, completed.text
    _start(client, route, bob)
    assert client.get(f"{route}/status", headers=bob).json()["status"] == "pending"

    assert client.delete(route, headers=bob).json() == {"ok": True}
    assert client.get(f"{route}/status", headers=bob).json()["status"] == "not_started"
    with pytest.raises(ProviderCredentialError):
        _credential(client, "bob-claude")


def test_anthropic_provider_keeps_its_full_sign_in(client: TestClient) -> None:
    app: Any = client.app
    admin = _auth(app, "admin")
    provider = {
        "provider_id": "claude-api",
        "display_name": "Claude API",
        "location": "controller",
        "config": {
            "preset": "anthropic",
            "auth_config": {"mode": "oauth", "provider": "anthropic_subscription"},
        },
    }
    assert client.post(ROUTES, json=provider, headers=admin).status_code == 200
    started = client.post(f"{ROUTES}/claude-api/oauth/anthropic/start", headers=admin)
    query = parse_qs(urlparse(started.json()["authorization_url"]).query)
    assert query["scope"] == [
        "org:create_api_key user:profile user:inference user:sessions:claude_code "
        "user:mcp_servers user:file_upload"
    ]


def _sign_in(client: TestClient, provider_id: str, headers: dict[str, str]) -> Any:
    route = f"{ROUTES}/{provider_id}/oauth/anthropic"
    state = _start(client, route, headers)
    return client.post(
        f"{route}/complete", json={"callback_input": f"code#{state}"}, headers=headers
    )


def _report_windows(client: TestClient, provider_id: str, token: str = TOKEN) -> None:
    """Claude Code reports a weekly window of the account of ``token``."""

    app: Any = client.app
    llm = app.state.providers.llm

    async def report() -> None:
        account = llm._harness_fingerprint(provider_id, "subscription_token", token)
        event = HarnessRateLimitEvent(
            status="allowed_warning",
            window="seven_day",
            utilization=0.64,
            resets_at=int(time.time()) + 3 * 24 * 60 * 60,
        )
        await llm._harness_rate_limits.record(provider_id, account, event)

    client.portal.call(report)


def _windows(usage: dict[str, Any]) -> dict[str, float | None]:
    return {
        name: usage[name]["used_percent"] if usage[name] else None
        for name in ("primary", "secondary")
    }


def test_signed_in_token_reads_the_account_usage(client: TestClient, anthropic: Anthropic) -> None:
    app: Any = client.app
    bob = _auth(app, "bob")
    assert client.post(ROUTES, json=_provider("bob-claude"), headers=bob).status_code == 200
    assert _sign_in(client, "bob-claude", bob).status_code == 200

    usage = client.get(f"{ROUTES}/bob-claude/usage", headers=bob)
    assert usage.status_code == 200, usage.text
    body = usage.json()
    assert body["ok"] is True
    assert body["source"] == "claude_code_subscription_usage"
    assert _windows(body) == {"primary": 41.0, "secondary": 78.0}
    assert anthropic.usage_requests == [f"Bearer {TOKEN}"]

    # The dashboard reads the same observation, and no render asks Anthropic again.
    [monitor] = [
        item
        for item in client.get("/api/v1/provider-monitor", headers=bob).json()
        if item["provider_id"] == "bob-claude"
    ]
    assert monitor["usage"]["source"] == "claude_code_subscription_usage"
    assert _windows(monitor["usage"]) == {"primary": 41.0, "secondary": 78.0}
    assert monitor["error"] is None
    assert client.get(f"{ROUTES}/bob-claude/usage", headers=bob).json() == body
    assert len(anthropic.usage_requests) == 1


OTHER_TOKEN = "sk-ant-oat01-synthetic-replaced"


@pytest.mark.parametrize(
    ("case", "asks_anthropic"),
    [
        ("scope_not_granted", False),
        ("token_replaced", False),
        ("unauthorized", True),
        ("forbidden", True),
        ("rate_limited", True),
        ("no_windows", True),
    ],
)
def test_without_account_usage_claude_code_reports_stay_the_source(
    client: TestClient, anthropic: Anthropic, case: str, asks_anthropic: bool
) -> None:
    if case == "scope_not_granted":
        anthropic.granted["scope"] = "user:inference"
    elif case == "no_windows":
        anthropic.usage = httpx.Response(200, json={"five_hour": None, "seven_day": None})
    elif case != "token_replaced":
        status = {"unauthorized": 401, "forbidden": 403, "rate_limited": 429}[case]
        anthropic.usage = httpx.Response(
            status,
            json={"error": {"type": "permission_error", "message": "oauth_scope_insufficient"}},
        )
    app: Any = client.app
    bob = _auth(app, "bob")
    assert client.post(ROUTES, json=_provider("bob-claude"), headers=bob).status_code == 200
    assert _sign_in(client, "bob-claude", bob).status_code == 200
    token = TOKEN
    if case == "token_replaced":
        # Pasted over the signed-in token: the sign-in's grant is not this token's.
        token = OTHER_TOKEN

        async def paste() -> None:
            await app.state.providers.secrets.set_secret(
                "claude_code_token_bob-claude", token, "bob@example.com"
            )

        client.portal.call(paste)
    _report_windows(client, "bob-claude", token)

    usage = client.get(f"{ROUTES}/bob-claude/usage", headers=bob)
    assert usage.status_code == 200, usage.text
    body = usage.json()
    assert body["ok"] is True
    assert body["source"] == "claude_code_rate_limit_events"
    assert _windows(body) == {"primary": None, "secondary": 64.0}
    assert anthropic.usage_requests == ([f"Bearer {TOKEN}"] if asks_anthropic else [])
    [monitor] = [
        item
        for item in client.get("/api/v1/provider-monitor", headers=bob).json()
        if item["provider_id"] == "bob-claude"
    ]
    assert monitor["error"] is None
    assert "usage endpoint" not in monitor["health_detail"].lower()


def test_a_pasted_token_never_reads_the_account_usage(
    client: TestClient, anthropic: Anthropic
) -> None:
    app: Any = client.app
    bob = _auth(app, "bob")

    async def paste() -> None:
        await app.state.providers.secrets.set_secret("bob-pasted", TOKEN, "bob@example.com")

    client.portal.call(paste)
    pasted = _provider("bob-claude", secret_name="bob-pasted")
    assert client.post(ROUTES, json=pasted, headers=bob).status_code == 200
    _report_windows(client, "bob-claude")

    body = client.get(f"{ROUTES}/bob-claude/usage", headers=bob).json()
    assert body["source"] == "claude_code_rate_limit_events"
    assert anthropic.usage_requests == []


def test_sign_in_refuses_a_short_lived_token(client: TestClient, anthropic: Anthropic) -> None:
    anthropic.granted["expires_in"] = 8 * 60 * 60
    app: Any = client.app
    bob = _auth(app, "bob")
    assert client.post(ROUTES, json=_provider("bob-claude"), headers=bob).status_code == 200

    refused = _sign_in(client, "bob-claude", bob)
    assert refused.status_code >= 400
    assert "expires in 8 hours" in refused.text
    assert _secret_rows(client, "claude_code_token_bob-claude") == []
    status = client.get(f"{ROUTES}/bob-claude/oauth/anthropic/status", headers=bob).json()
    assert status["status"] != "authorized"


def test_a_refused_new_sign_in_keeps_the_working_token(
    client: TestClient, anthropic: Anthropic
) -> None:
    app: Any = client.app
    bob = _auth(app, "bob")
    assert client.post(ROUTES, json=_provider("bob-claude"), headers=bob).status_code == 200
    assert _sign_in(client, "bob-claude", bob).status_code == 200

    # A token that cannot run models is useless to Claude Code, however long it lasts.
    anthropic.granted = {
        "access_token": OTHER_TOKEN,
        "expires_in": ONE_YEAR,
        "scope": "user:profile",
    }
    refused = _sign_in(client, "bob-claude", bob)
    assert refused.status_code >= 400
    assert "run models" in refused.text
    assert _credential(client, "bob-claude") == TOKEN
