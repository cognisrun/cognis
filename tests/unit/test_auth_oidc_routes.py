"""Single sign-on through the HTTP routes, against a scripted identity provider."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from cognis.api.app import create_app
from cognis.api.routes.auth_oidc import STATE_COOKIE_NAME
from cognis.api.routes.system import _sso_diagnostics
from cognis.providers.auth.oidc import OidcClient, OidcClientSettings
from cognis.security import RequestRateLimiter
from cognis.store.models import User, UserSsoIdentity
from cognis.store.queries import create_user, disable_user, upsert_setting
from tests.unit.oidc_fake_provider import CLIENT_ID, CLIENT_SECRET, ISSUER, FakeProvider

BASE_URL = "https://cognis.example.com"
SSO_ENV = {
    "COGNIS_OIDC_ISSUER": ISSUER,
    "COGNIS_OIDC_CLIENT_ID": CLIENT_ID,
    "COGNIS_OIDC_CLIENT_SECRET": CLIENT_SECRET,
    "COGNIS_OIDC_DISPLAY_NAME": "Example ID",
    "COGNIS_PUBLIC_BASE_URL": BASE_URL,
}
SESSION_COOKIE = "cognis_session"
PASSWORD = "password123"


@contextmanager
def _server(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, env: dict[str, str] | None = None
) -> Iterator[tuple[TestClient, FakeProvider]]:
    """A started app whose single sign-on client talks to a scripted provider."""
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("COGNIS_HOST", "127.0.0.1")
    monkeypatch.setenv("COGNIS_INTARIS_URL", "http://localhost:8060")
    monkeypatch.setenv("COGNIS_MNEMORY_URL", "http://localhost:8050")
    for name in SSO_ENV:
        monkeypatch.delenv(name, raising=False)
    for name, value in (env or {}).items():
        monkeypatch.setenv(name, value)
    provider = FakeProvider()
    with TestClient(create_app(), base_url=BASE_URL, follow_redirects=False) as client:
        state = client.app.state
        scripted: OidcClient | None = None
        if state.oidc_client is not None:
            config = state.config
            scripted = OidcClient(
                OidcClientSettings(
                    issuer=config.oidc_issuer,
                    client_id=config.oidc_client_id,
                    client_secret=config.oidc_client_secret,
                    scopes=config.oidc_scopes,
                    redirect_uri=config.oidc_redirect_uri,
                ),
                transport=httpx.MockTransport(provider.handler),
            )
            state.oidc_client = scripted
        try:
            yield client, provider
        finally:
            if scripted is not None:
                client.portal.call(scripted.aclose)


def _add_user(
    client: TestClient,
    email: str = "ada@example.com",
    *,
    role: str = "user",
    disabled: bool = False,
) -> None:
    state = client.app.state

    async def add() -> None:
        async with state.session_factory() as session:
            await create_user(
                session,
                email=email,
                name="Ada",
                password_hash=state.password_hasher.hash(PASSWORD),
                role=role,
            )
            if disabled:
                await disable_user(session, email, disabled_by="admin@example.com")
            await session.commit()

    client.portal.call(add)


def _set(client: TestClient, key: str, value: object) -> None:
    async def write() -> None:
        async with client.app.state.session_factory() as session:
            await upsert_setting(session, key=key, value=value, category="security")
            await session.commit()

    client.portal.call(write)


def _start(client: TestClient, return_to: str | None = None) -> str:
    """Click the single sign-on button; returns the provider URL the browser goes to."""
    response = client.get(
        "/api/auth/oidc/login", params={"returnTo": return_to} if return_to is not None else None
    )
    assert response.status_code == 302, response.text
    assert response.headers["cache-control"] == "no-store"
    return str(response.headers["location"])


def _state_of(authorization_url: str) -> str:
    return parse_qs(urlsplit(authorization_url).query)["state"][0]


def _return(
    client: TestClient, provider: FakeProvider, authorization_url: str, **params: str
) -> httpx.Response:
    """Sign in at the provider and follow its redirect back to Cognis."""
    query = {
        "code": provider.authorize(authorization_url),
        "state": _state_of(authorization_url),
        **params,
    }
    return client.get("/api/auth/oidc/callback", params=query)


def _sign_in(client: TestClient, provider: FakeProvider, return_to: str | None = None) -> str:
    """One whole round trip; returns where the browser ends."""
    response = _return(client, provider, _start(client, return_to))
    assert response.status_code == 302, response.text
    assert response.headers["cache-control"] == "no-store"
    return str(response.headers["location"])


def _password_login(client: TestClient, email: str) -> httpx.Response:
    return client.post("/api/auth/login", json={"email": email, "password": PASSWORD})


def test_without_configuration_there_is_no_single_sign_on(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with _server(monkeypatch, tmp_path) as (client, _provider):
        assert client.get("/api/auth/methods").json() == {"password": True, "sso": None}
        assert client.get("/api/auth/oidc/login").status_code == 404
        assert client.get("/api/auth/oidc/callback?code=a&state=b").status_code == 404

        _add_user(client, "admin@example.com", role="admin")
        assert _password_login(client, "admin@example.com").status_code == 200
        # Nobody could ever sign in to an account without a password.
        created = client.post(
            "/api/v1/admin/users", json={"email": "grace@example.com", "name": "Grace"}
        )
        assert created.status_code == 400
        assert created.json()["error"]["code"] == "validation_error"
        users = client.get("/api/v1/admin/users").json()["items"]
        assert [(user["has_password"], user["sso_linked"]) for user in users] == [(True, False)]
        unlinked = client.delete("/api/v1/admin/users/admin@example.com/sso-identity")
        assert unlinked.status_code == 404


def test_sign_in_links_the_account_and_issues_a_browser_session(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with _server(monkeypatch, tmp_path, SSO_ENV) as (client, provider):
        assert client.get("/api/auth/methods").json() == {
            "password": True,
            "sso": {"display_name": "Example ID", "login_url": "/api/auth/oidc/login"},
        }
        _add_user(client)

        started = client.get("/api/auth/oidc/login", params={"returnTo": "/chat/c_1?tab=a"})
        assert started.status_code == 302
        authorization_url = started.headers["location"]
        query = parse_qs(urlsplit(authorization_url).query)
        assert authorization_url.startswith(f"{ISSUER}/authorize?")
        assert query["client_id"] == [CLIENT_ID]
        assert query["redirect_uri"] == [f"{BASE_URL}/api/auth/oidc/callback"]
        (state_cookie,) = started.headers.get_list("set-cookie")
        attributes = {part.strip().lower() for part in state_cookie.split(";")[1:]}
        assert state_cookie.startswith(f"{STATE_COOKIE_NAME}=")
        assert {
            "httponly",
            "secure",
            "samesite=lax",
            "path=/api/auth/oidc",
            "max-age=600",
        } <= attributes
        # The cookie carries the PKCE verifier and nonce: neither is readable in it.
        assert query["state"][0] not in state_cookie and query["nonce"][0] not in state_cookie

        returned = _return(client, provider, authorization_url)

        assert returned.status_code == 302
        assert returned.headers["location"] == (
            "/login?sso=complete&returnTo=%2Fchat%2Fc_1%3Ftab%3Da"
        )
        assert client.cookies.get(SESSION_COOKIE)
        # The state is spent: the browser forgets it.
        assert client.cookies.get(STATE_COOKIE_NAME) is None
        profile = client.get("/api/auth/me").json()
        assert (profile["email"], profile["has_password"]) == ("ada@example.com", True)
        # The code was redeemed with this server's client credentials, once.
        (token_request,) = provider.token_requests
        assert token_request.headers["authorization"].startswith("Basic ")

        async def stored() -> tuple[Any, Any]:
            async with client.app.state.session_factory() as session:
                identity = (await session.execute(select(UserSsoIdentity))).scalar_one()
                user = await session.get(User, "ada@example.com")
                return identity, user

        identity, user = client.portal.call(stored)
        assert (identity.issuer, identity.subject, identity.user_email) == (
            ISSUER,
            "subject-1",
            "ada@example.com",
        )
        assert user.last_login_at is not None


def test_a_sign_in_never_ends_on_another_site(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with _server(monkeypatch, tmp_path, SSO_ENV) as (client, provider):
        _add_user(client)

        for target in ("https://evil.example.com/", "//evil.example.com", "/\\evil.example.com"):
            assert _sign_in(client, provider, target) == "/login?sso=complete&returnTo=%2F"


def test_the_callback_needs_the_state_this_browser_started_with(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with _server(monkeypatch, tmp_path, SSO_ENV) as (client, provider):
        _add_user(client)

        def rejected(response: httpx.Response) -> None:
            assert response.status_code == 302
            assert response.headers["location"] == "/login?sso_error=expired"
            assert client.cookies.get(SESSION_COOKIE) is None
            # Nothing was sent to the provider for a response nobody asked for.
            assert provider.token_requests == []

        # Someone else's finished sign-in, replayed into a browser that started none.
        attacker_url = _start(client)
        client.cookies.clear()
        rejected(_return(client, provider, attacker_url))

        # The same link in a browser that has its own sign-in in progress.
        _start(client)
        rejected(_return(client, provider, attacker_url))

        # A changed or missing state.
        own_url = _start(client)
        rejected(_return(client, provider, own_url, state="guessed"))
        own_url = _start(client)
        rejected(
            client.get("/api/auth/oidc/callback", params={"code": provider.authorize(own_url)})
        )

        # A cookie this server did not seal.
        own_url = _start(client)
        client.cookies.set(STATE_COOKIE_NAME, "forged", domain="cognis.example.com")
        rejected(_return(client, provider, own_url))


def test_provider_and_token_failures_return_to_the_login_page_with_a_reason(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with _server(monkeypatch, tmp_path, SSO_ENV) as (client, provider):
        _add_user(client)

        def outcome(**params: str) -> str:
            url = _start(client)
            response = client.get(
                "/api/auth/oidc/callback", params={"state": _state_of(url), **params}
            )
            assert response.status_code == 302
            assert client.cookies.get(SESSION_COOKIE) is None
            assert client.cookies.get(STATE_COOKIE_NAME) is None
            return str(response.headers["location"])

        assert outcome(error="access_denied") == "/login?sso_error=provider_denied"
        assert outcome(error="server_error") == "/login?sso_error=unavailable"
        assert outcome() == "/login?sso_error=unavailable"
        assert provider.token_requests == []

        # The provider refuses the code: it was used before or is too old.
        provider.token_status = 400
        provider.token_error = {"error": "invalid_grant"}
        assert outcome(code="code-1") == "/login?sso_error=expired"
        assert len(provider.token_requests) == 1

        # An ID token made for another request.
        provider.token_status = 200
        provider.token_error = None
        url = _start(client)
        provider.authorize(url)
        provider.claims = {"nonce": "another-request"}
        response = client.get(
            "/api/auth/oidc/callback", params={"code": "code-1", "state": _state_of(url)}
        )
        assert response.headers["location"] == "/login?sso_error=expired"
        assert client.cookies.get(SESSION_COOKIE) is None


def test_an_unreachable_provider_is_reported_when_the_sign_in_starts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with _server(monkeypatch, tmp_path, SSO_ENV) as (client, provider):
        provider.down = True

        response = client.get("/api/auth/oidc/login")

        assert response.status_code == 302
        assert response.headers["location"] == "/login?sso_error=unavailable"
        assert client.cookies.get(STATE_COOKIE_NAME) is None


def test_unknown_people_get_an_account_only_when_the_administrator_allows_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with _server(monkeypatch, tmp_path, SSO_ENV) as (client, provider):
        assert _sign_in(client, provider) == "/login?sso_error=not_provisioned"
        assert client.cookies.get(SESSION_COOKIE) is None
        assert client.get("/api/auth/me").status_code == 401

        _set(client, "security.sso_auto_provision", True)
        _set(client, "security.sso_auto_provision_domains", ["example.org"])
        assert _sign_in(client, provider) == "/login?sso_error=not_provisioned"

        _set(client, "security.sso_auto_provision_domains", ["example.com"])
        assert _sign_in(client, provider) == "/login?sso=complete&returnTo=%2F"
        profile = client.get("/api/auth/me").json()
        assert (profile["email"], profile["name"], profile["role"], profile["has_password"]) == (
            "ada@example.com",
            "Ada Lovelace",
            "user",
            False,
        )

        # The account has no password to change, and none to sign in with.
        changed = client.post(
            "/api/auth/change-password",
            json={"current_password": "anything123", "new_password": "something456"},
        )
        assert changed.status_code == 409
        assert changed.json()["error"]["code"] == "password_not_set"
        client.cookies.clear()
        assert _password_login(client, "ada@example.com").status_code == 401


def test_the_provider_owns_the_second_factor(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with _server(monkeypatch, tmp_path, SSO_ENV) as (client, provider):
        _add_user(client)
        _set(client, "security.mfa_policy", "required")

        # A password login must enroll a TOTP factor first.
        challenge = _password_login(client, "ada@example.com").json()
        assert challenge["status"] == "mfa_setup_required"
        assert client.cookies.get(SESSION_COOKIE) is None

        # Single sign-on does not: the provider is responsible for its own factors.
        assert _sign_in(client, provider) == "/login?sso=complete&returnTo=%2F"
        assert client.get("/api/auth/me").status_code == 200


def test_disabled_accounts_are_not_signed_in(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with _server(monkeypatch, tmp_path, SSO_ENV) as (client, provider):
        _add_user(client, disabled=True)

        assert _sign_in(client, provider) == "/login?sso_error=account_disabled"
        assert client.cookies.get(SESSION_COOKIE) is None


def test_callbacks_are_limited_per_client_address(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with _server(monkeypatch, tmp_path, SSO_ENV) as (client, provider):
        _add_user(client)
        client.app.state.sso_callback_rate_limiter = RequestRateLimiter(
            read_requests_per_minute=2, write_requests_per_minute=0
        )

        assert _sign_in(client, provider) == "/login?sso=complete&returnTo=%2F"
        assert _sign_in(client, provider) == "/login?sso=complete&returnTo=%2F"
        assert _sign_in(client, provider) == "/login?sso_error=rate_limited"
        assert len(provider.token_requests) == 2


def test_an_administrator_sees_and_removes_the_link(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with _server(monkeypatch, tmp_path, SSO_ENV) as (client, provider):
        _add_user(client, "admin@example.com", role="admin")
        _add_user(client, "ada@example.com")
        _sign_in(client, provider)
        ada_session = client.cookies.get(SESSION_COOKIE)
        assert ada_session

        # Removing a link is an administrator's decision.
        assert client.delete("/api/v1/admin/users/ada@example.com/sso-identity").status_code == 403

        client.cookies.clear()
        assert _password_login(client, "admin@example.com").status_code == 200
        users = {user["email"]: user for user in client.get("/api/v1/admin/users").json()["items"]}
        assert users["ada@example.com"]["sso_linked"] is True
        assert users["admin@example.com"]["sso_linked"] is False
        assert client.get("/api/v1/admin/users/ada@example.com").json()["sso_linked"] is True

        # A passwordless account for someone who will arrive through single sign-on.
        created = client.post(
            "/api/v1/admin/users", json={"email": "grace@example.com", "name": "Grace"}
        )
        assert created.status_code == 201
        assert (created.json()["has_password"], created.json()["sso_linked"]) == (False, False)

        removed = client.delete("/api/v1/admin/users/ada@example.com/sso-identity")
        assert removed.status_code == 200
        assert removed.json()["sso_linked"] is False
        again = client.delete("/api/v1/admin/users/ada@example.com/sso-identity")
        assert again.status_code == 404
        missing = client.delete("/api/v1/admin/users/nobody@example.com/sso-identity")
        assert missing.status_code == 404

        # The sessions of the unlinked account ended with the link.
        client.cookies.clear()
        client.cookies.set(SESSION_COOKIE, ada_session, domain="cognis.example.com")
        assert client.get("/api/auth/me").status_code == 401

        # The next sign-in with the verified email links the account again.
        client.cookies.clear()
        assert _sign_in(client, provider) == "/login?sso=complete&returnTo=%2F"
        assert client.get("/api/auth/me").json()["email"] == "ada@example.com"


def test_a_concurrent_first_sign_in_is_resolved_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Two replicas link one identity at once: the loser signs in to the winner's link."""
    from cognis.core import sso_login

    with _server(monkeypatch, tmp_path, SSO_ENV) as (client, provider):
        _add_user(client)
        create = sso_login.create_sso_identity
        attempts = 0

        async def lose_the_race(session: Any, **identity: str) -> Any:
            nonlocal attempts
            attempts += 1
            # The other replica commits its link after this one looked for it.
            async with client.app.state.session_factory() as winner:
                await create(winner, **identity)
                await winner.commit()
            return await create(session, **identity)

        monkeypatch.setattr(sso_login, "create_sso_identity", lose_the_race)

        assert _sign_in(client, provider) == "/login?sso=complete&returnTo=%2F"
        assert attempts == 1
        assert client.get("/api/auth/me").json()["email"] == "ada@example.com"

        async def identities() -> int:
            async with client.app.state.session_factory() as session:
                return len((await session.execute(select(UserSsoIdentity))).scalars().all())

        assert client.portal.call(identities) == 1


async def test_diagnostics_report_the_provider_state() -> None:
    def request(client: object) -> Any:
        return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(oidc_client=client)))

    assert await _sso_diagnostics(request(None)) == {
        "sso_issuer": None,
        "sso_status": "not_configured",
        "sso_error": None,
    }

    provider = FakeProvider()
    provider.discovery_status = 503
    client = OidcClient(
        OidcClientSettings(
            issuer=ISSUER,
            client_id=CLIENT_ID,
            client_secret="",
            scopes=("openid",),
            redirect_uri=f"{BASE_URL}/api/auth/oidc/callback",
        ),
        transport=httpx.MockTransport(provider.handler),
    )
    try:
        assert (await _sso_diagnostics(request(client)))["sso_status"] == "unknown"
        with pytest.raises(Exception, match="discovery_failed"):
            await client.authorization_request()
        assert await _sso_diagnostics(request(client)) == {
            "sso_issuer": ISSUER,
            "sso_status": "unhealthy",
            "sso_error": "discovery_failed",
        }
    finally:
        await client.aclose()
