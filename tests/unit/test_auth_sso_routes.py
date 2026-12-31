"""Single sign-on through the HTTP routes, against scripted identity providers."""

from __future__ import annotations

import secrets
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from cognis.api.app import create_app
from cognis.api.routes.auth_sso import SECURE_COOKIE_NAME as COOKIE_NAME
from cognis.core import sso_login
from cognis.core.sso_login import SsoLogins
from cognis.providers.auth.sso import build_sso_provider
from cognis.security import RequestRateLimiter
from cognis.store.models import UserSsoIdentity
from cognis.store.queries import create_user, disable_user, upsert_setting
from tests.unit.sso_fake_provider import (
    CLIENT_ID,
    CLIENT_SECRET,
    ISSUER,
    FakeGithub,
    FakeProvider,
    challenge_of,
)

BASE_URL = "https://cognis.example.com"
OWN_PAGE = {"Origin": BASE_URL}
SSO_ENV = {
    "COGNIS_PUBLIC_BASE_URL": BASE_URL,
    "COGNIS_SSO_PROVIDERS": "company,github",
    "COGNIS_SSO_COMPANY_NAME": "Company ID",
    "COGNIS_SSO_COMPANY_ISSUER": ISSUER,
    "COGNIS_SSO_COMPANY_CLIENT_ID": CLIENT_ID,
    "COGNIS_SSO_COMPANY_CLIENT_SECRET": CLIENT_SECRET,
    "COGNIS_SSO_GITHUB_CLIENT_ID": "gh-client",
    "COGNIS_SSO_GITHUB_CLIENT_SECRET": "gh-secret",
}
SESSION_COOKIE = "cognis_session"
PASSWORD = "password123"


class Providers:
    def __init__(self) -> None:
        self.company = FakeProvider()
        self.github = FakeGithub()

    def authorize(self, provider: str, url: str) -> str:
        return (self.company if provider == "company" else self.github).authorize(url)


@contextmanager
def _server(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, env: dict[str, str] | None = SSO_ENV
) -> Iterator[tuple[TestClient, Providers]]:
    """A started app whose identity providers are scripted."""
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("COGNIS_HOST", "127.0.0.1")
    monkeypatch.setenv("COGNIS_INTARIS_URL", "http://localhost:8060")
    monkeypatch.setenv("COGNIS_MNEMORY_URL", "http://localhost:8050")
    for name, value in (env or {}).items():
        monkeypatch.setenv(name, value)
    fakes = Providers()
    with TestClient(create_app(), base_url=BASE_URL, follow_redirects=False) as client:
        state = client.app.state
        handlers = {"company": fakes.company.handler, "github": fakes.github.handler}
        scripted = SsoLogins(
            {
                provider.id: build_sso_provider(
                    provider,
                    redirect_uri=BASE_URL + provider.callback_path,
                    transport=httpx.MockTransport(handlers[provider.id]),
                )
                for provider in state.config.sso_providers
            },
            state.sso_logins.sealer,
        )
        state.sso_logins = scripted
        try:
            yield client, fakes
        finally:
            for provider in scripted.providers.values():
                client.portal.call(provider.aclose)


def _add_user(
    client: TestClient,
    email: str = "ada@example.com",
    *,
    password: bool = True,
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
                password_hash=state.password_hasher.hash(PASSWORD) if password else None,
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


def _links(client: TestClient) -> list[tuple[str, str, str]]:
    async def read() -> list[tuple[str, str, str]]:
        async with client.app.state.session_factory() as session:
            rows = (await session.scalars(select(UserSsoIdentity))).all()
            return sorted((row.provider_id, row.subject, row.user_email) for row in rows)

    return client.portal.call(read)


def _password_login(client: TestClient, email: str) -> httpx.Response:
    return client.post("/api/auth/login", json={"email": email, "password": PASSWORD})


def _start(http: TestClient, provider: str = "company", **params: str) -> str:
    """Press the provider's button; returns where the browser goes."""
    response = http.get(f"/api/auth/sso/{provider}/start", params=params)
    assert response.status_code == 303, response.text
    assert response.headers["cache-control"] == "no-store"
    return str(response.headers["location"])


def _state_of(url: str) -> str:
    return parse_qs(urlsplit(url).query)["state"][0]


def _return(
    client: TestClient, fakes: Providers, url: str, provider: str = "company", **params: str
) -> httpx.Response:
    """Sign in at the provider and follow its redirect back to Cognis."""
    query = {"code": fakes.authorize(provider, url), "state": _state_of(url), **params}
    return client.get(f"/api/auth/sso/{provider}/callback", params=query)


def _round_trip(
    client: TestClient, fakes: Providers, provider: str = "company", return_to: str | None = None
) -> str:
    """Start and come back; returns where the web app goes on."""
    params = {"return_to": return_to} if return_to is not None else {}
    response = _return(client, fakes, _start(client, provider, **params), provider)
    assert response.status_code == 303, response.text
    return str(response.headers["location"])


def _sign_in(client: TestClient, fakes: Providers, provider: str = "company") -> httpx.Response:
    """The whole browser sign-in, finished by the web app."""
    landing = _round_trip(client, fakes, provider)
    assert landing.startswith("/login?sso=return"), landing
    return client.post("/api/auth/sso/finish", json={}, headers=OWN_PAGE)


def test_a_default_port_in_the_public_address_still_matches_the_page(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Browsers leave the default port out of ``Origin``."""
    env = {**SSO_ENV, "COGNIS_PUBLIC_BASE_URL": "https://Cognis.Example.com:443"}
    with _server(monkeypatch, tmp_path, env=env) as (client, fakes):
        _add_user(client, password=False)

        assert _sign_in(client, fakes).status_code == 200


def test_without_providers_there_is_no_single_sign_on(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with _server(monkeypatch, tmp_path, env=None) as (client, _fakes):
        assert client.get("/api/auth/methods").json() == {"sso": []}
        started = client.get("/api/auth/sso/company/start")
        assert started.headers["location"] == (
            "/login?sso=failed&provider=company&reason=not_found"
        )
        _add_user(client, "admin@example.com", role="admin")
        assert _password_login(client, "admin@example.com").status_code == 200
        # Nobody could ever sign in to an account without a password.
        created = client.post("/api/v1/admin/users", json={"email": "grace@example.com"})
        assert created.status_code == 400


def test_an_account_made_for_single_sign_on_is_linked_by_its_verified_email(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with _server(monkeypatch, tmp_path) as (client, fakes):
        assert client.get("/api/auth/methods").json() == {
            "sso": [
                {"id": "company", "name": "Company ID", "type": "oidc"},
                {"id": "github", "name": "GitHub", "type": "github"},
            ]
        }
        _add_user(client, password=False)

        authorization_url = _start(client, return_to="/chat/c_1?tab=a")
        query = parse_qs(urlsplit(authorization_url).query)
        assert authorization_url.startswith("https://idp.example.com/authorize?")
        assert query["redirect_uri"] == [f"{BASE_URL}/api/auth/sso/company/callback"]
        attempt_cookie = client.cookies.get(COOKIE_NAME)
        assert attempt_cookie
        # The cookie carries the PKCE verifier and nonce: neither is readable in it.
        assert query["state"][0] not in attempt_cookie

        landing = _return(client, fakes, authorization_url)
        # The code left the address; the web app finishes the sign-in.
        assert landing.headers["location"] == (
            "/login?sso=return&provider=company&returnTo=%2Fchat%2Fc_1%3Ftab%3Da"
        )
        assert client.cookies.get(SESSION_COOKIE) is None
        assert fakes.company.token_requests == []

        finished = client.post("/api/auth/sso/finish", json={}, headers=OWN_PAGE)
        assert finished.status_code == 200, finished.text
        assert finished.json()["status"] == "authenticated"
        assert finished.json()["user"]["email"] == "ada@example.com"
        assert client.cookies.get(SESSION_COOKIE)
        assert client.cookies.get(COOKIE_NAME) is None
        profile = client.get("/api/auth/me").json()
        assert (profile["email"], profile["has_password"]) == ("ada@example.com", False)
        assert _links(client) == [("company", "subject-1", "ada@example.com")]

        # The next sign-in finds the link; a changed address at the provider does not matter.
        client.cookies.clear()
        fakes.company.email = "someone.else@example.com"
        assert _sign_in(client, fakes).json()["user"]["email"] == "ada@example.com"
        links = client.get("/api/auth/sso/links").json()
        assert [(link["provider"], link["provider_email"]) for link in links] == [
            ("company", "someone.else@example.com")
        ]


def test_an_account_with_a_password_is_never_linked_by_email(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Otherwise single sign-on would get past the account's own second factor."""
    with _server(monkeypatch, tmp_path) as (client, fakes):
        _add_user(client)

        refused = _sign_in(client, fakes)

        assert refused.status_code == 403
        assert refused.json()["error"]["code"] == "password_account"
        assert "Settings" in refused.json()["error"]["message"]
        assert client.cookies.get(SESSION_COOKIE) is None
        assert client.cookies.get(COOKIE_NAME) is None
        assert _links(client) == []


def test_linking_needs_the_accounts_second_factor(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import pyotp

    with _server(monkeypatch, tmp_path) as (client, _fakes):
        _add_user(client)
        assert _password_login(client, "ada@example.com").status_code == 200

        def link(code: str | None = None) -> httpx.Response:
            return client.post(
                "/api/auth/sso/company/link",
                json={"current_password": PASSWORD, "code": code},
                headers=OWN_PAGE,
            )

        # Under the required policy an account first needs a factor of its own here.
        _set(client, "security.mfa_policy", "required")
        refused = link()
        assert (refused.status_code, refused.json()["error"]["code"]) == (
            409,
            "mfa_enrollment_required",
        )

        started = client.post(
            "/api/auth/mfa/enroll/start", json={"current_password": PASSWORD}
        ).json()
        totp = pyotp.TOTP(started["secret"])
        # Each code works once, so every step takes the next one.
        codes = iter(totp.at(time.time() + offset) for offset in (-30, 0, 30))
        confirmed = client.post(
            "/api/auth/mfa/enroll/confirm",
            json={"challenge_token": started["challenge_token"], "code": next(codes)},
        )
        assert confirmed.status_code == 200, confirmed.text
        # Enrolling signed the account out everywhere.
        challenge = _password_login(client, "ada@example.com").json()
        verified = client.post(
            "/api/auth/mfa/verify",
            json={"challenge_token": challenge["challenge_token"], "code": next(codes)},
        )
        assert verified.status_code == 200, verified.text

        for code in (None, "000000"):
            missing = link(code)
            assert (missing.status_code, missing.json()["error"]["code"]) == (
                403,
                "wrong_credentials",
            )
        assert link(next(codes)).status_code == 200


def test_the_owner_links_an_identity_after_the_password(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with _server(monkeypatch, tmp_path) as (client, fakes):
        _add_user(client)
        assert _password_login(client, "ada@example.com").status_code == 200

        wrong = client.post(
            "/api/auth/sso/company/link", json={"current_password": "wrong-one"}, headers=OWN_PAGE
        )
        assert (wrong.status_code, wrong.json()["error"]["code"]) == (403, "wrong_credentials")
        elsewhere = client.post(
            "/api/auth/sso/company/link",
            json={"current_password": PASSWORD},
            headers={"Origin": "https://evil.example.com"},
        )
        assert elsewhere.status_code == 403

        started = client.post(
            "/api/auth/sso/company/link", json={"current_password": PASSWORD}, headers=OWN_PAGE
        )
        assert started.status_code == 200, started.text
        url = started.json()["authorization_url"]
        # Another address at the provider is fine: the owner chose this identity.
        fakes.company.email = "ada.private@example.org"
        landing = _return(client, fakes, url)
        assert landing.headers["location"] == "/settings?tab=account&sso=return&provider=company"
        # A link cannot be finished as a sign-in, and the other way round.
        assert client.post("/api/auth/sso/finish", json={}, headers=OWN_PAGE).status_code == 409

        landing = _return(
            client,
            fakes,
            client.post(
                "/api/auth/sso/company/link", json={"current_password": PASSWORD}, headers=OWN_PAGE
            ).json()["authorization_url"],
        )
        linked = client.post("/api/auth/sso/link/finish", headers=OWN_PAGE)
        assert linked.status_code == 200, linked.text
        assert [(item["provider"], item["provider_email"]) for item in linked.json()] == [
            ("company", "ada.private@example.org")
        ]
        assert client.cookies.get(COOKIE_NAME) is None

        # From now on the person can sign in either way, without the password.
        client.cookies.clear()
        assert _sign_in(client, fakes).json()["user"]["email"] == "ada@example.com"
        client.cookies.clear()
        assert _password_login(client, "ada@example.com").status_code == 200


def test_an_identity_links_to_one_account_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with _server(monkeypatch, tmp_path) as (client, fakes):
        _add_user(client, "grace@example.com", password=False)
        fakes.company.email = "grace@example.com"
        assert _sign_in(client, fakes).status_code == 200

        client.cookies.clear()
        _add_user(client)
        assert _password_login(client, "ada@example.com").status_code == 200
        url = client.post(
            "/api/auth/sso/company/link", json={"current_password": PASSWORD}, headers=OWN_PAGE
        ).json()["authorization_url"]
        _return(client, fakes, url)
        taken = client.post("/api/auth/sso/link/finish", headers=OWN_PAGE)
        assert (taken.status_code, taken.json()["error"]["code"]) == (409, "identity_taken")
        assert _links(client) == [("company", "subject-1", "grace@example.com")]


def test_a_recreated_identity_does_not_take_over_a_linked_account(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with _server(monkeypatch, tmp_path) as (client, fakes):
        _add_user(client, password=False)
        assert _sign_in(client, fakes).status_code == 200

        client.cookies.clear()
        fakes.company.subject = "subject-2"
        conflict = _sign_in(client, fakes)
        assert (conflict.status_code, conflict.json()["error"]["code"]) == (
            409,
            "identity_conflict",
        )
        assert _links(client) == [("company", "subject-1", "ada@example.com")]


@pytest.mark.parametrize(
    ("claims", "code"),
    [
        ({"email_verified": False}, "email_unverified"),
        ({"email": None}, "email_missing"),
    ],
)
def test_a_first_sign_in_needs_a_verified_email(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, claims: dict[str, Any], code: str
) -> None:
    with _server(monkeypatch, tmp_path) as (client, fakes):
        _add_user(client, password=False)
        fakes.company.claims = {name: value for name, value in claims.items() if value is not None}
        fakes.company.drop_claims = {name for name, value in claims.items() if value is None}
        fakes.company.include_access_token = False

        refused = _sign_in(client, fakes)

        assert refused.json()["error"]["code"] == code
        assert _links(client) == []


def test_unknown_people_get_an_account_only_in_listed_domains(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with _server(monkeypatch, tmp_path) as (client, fakes):
        assert _sign_in(client, fakes).json()["error"]["code"] == "not_provisioned"

        _set(client, "security.sso_auto_provision_domains", ["example.org"])
        assert _sign_in(client, fakes).json()["error"]["code"] == "not_provisioned"

        _set(client, "security.sso_auto_provision_domains", ["Example.com"])
        created = _sign_in(client, fakes)
        assert created.status_code == 200, created.text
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
        assert (changed.status_code, changed.json()["error"]["code"]) == (409, "password_not_set")
        client.cookies.clear()
        assert _password_login(client, "ada@example.com").status_code == 401


def test_the_provider_owns_the_second_factor(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with _server(monkeypatch, tmp_path) as (client, fakes):
        _add_user(client, password=False)
        _set(client, "security.mfa_policy", "required")

        signed_in = _sign_in(client, fakes)

        assert signed_in.json()["status"] == "authenticated"
        assert client.get("/api/auth/me").status_code == 200


def test_disabled_accounts_are_not_signed_in(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with _server(monkeypatch, tmp_path) as (client, fakes):
        _add_user(client, password=False, disabled=True)

        assert _sign_in(client, fakes).json()["error"]["code"] == "account_disabled"
        assert client.cookies.get(SESSION_COOKIE) is None


def test_the_callback_needs_the_attempt_this_browser_started(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with _server(monkeypatch, tmp_path) as (client, fakes):
        _add_user(client, password=False)

        def rejected(response: httpx.Response) -> None:
            assert response.headers["location"] == "/login?sso=failed&reason=expired"
            assert client.cookies.get(COOKIE_NAME) is None
            # Nothing reaches the provider for a response nobody asked for.
            assert fakes.company.token_requests == []

        # Someone else's finished sign-in, replayed into a browser that started none.
        attacker_url = _start(client)
        client.cookies.clear()
        rejected(_return(client, fakes, attacker_url))
        # The same link in a browser that has its own sign-in in progress.
        _start(client)
        rejected(_return(client, fakes, attacker_url))
        # A changed state, a cookie this server did not seal, or another provider's path.
        rejected(_return(client, fakes, _start(client), state="guessed"))
        own_url = _start(client)
        client.cookies.set(COOKIE_NAME, "forged", domain="cognis.example.com", path="/")
        rejected(_return(client, fakes, own_url))
        own_url = _start(client)
        rejected(
            client.get(
                "/api/auth/sso/github/callback",
                params={"code": "code-1", "state": _state_of(own_url)},
            )
        )
        # Finishing without a returned attempt, or from another website.
        assert client.post("/api/auth/sso/finish", json={}, headers=OWN_PAGE).status_code == 409
        _round_trip(client, fakes)
        assert client.post("/api/auth/sso/finish", json={}).status_code == 403


def test_provider_answers_return_to_the_login_page_with_a_reason(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with _server(monkeypatch, tmp_path) as (client, fakes):

        def landing(**params: str) -> str:
            url = _start(client)
            response = client.get(
                "/api/auth/sso/company/callback", params={"state": _state_of(url), **params}
            )
            return str(response.headers["location"])

        assert landing(error="access_denied") == "/login?sso=cancelled&provider=company"
        assert landing(error="server_error") == (
            "/login?sso=failed&provider=company&reason=unavailable"
        )
        assert landing() == "/login?sso=failed&provider=company&reason=unavailable"
        # RFC 9207: an authorization response from another issuer.
        url = _start(client)
        mixed_up = client.get(
            "/api/auth/sso/company/callback",
            params={"code": "c", "state": _state_of(url), "iss": "https://evil.example.com"},
        )
        assert mixed_up.headers["location"] == (
            "/login?sso=failed&provider=company&reason=unavailable"
        )

        # The provider refuses the code at the exchange.
        fakes.company.token_status = 400
        fakes.company.token_error = {"error": "invalid_grant"}
        expired = _sign_in(client, fakes)
        assert (expired.status_code, expired.json()["error"]["code"]) == (409, "expired")


def test_an_unreachable_provider_is_reported_when_the_sign_in_starts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with _server(monkeypatch, tmp_path) as (client, fakes):
        fakes.company.down = True

        down = client.get("/api/auth/sso/company/start", params={"return_to": "/x"})

        assert down.headers["location"] == "/login?sso=failed&provider=company&reason=unavailable"
        assert client.cookies.get(COOKIE_NAME) is None


def test_a_sign_in_never_ends_on_another_site(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with _server(monkeypatch, tmp_path) as (client, fakes):
        for target in ("https://evil.example.com/", "//evil.example.com", "/\\evil.example.com"):
            assert _round_trip(client, fakes, return_to=target) == (
                "/login?sso=return&provider=company"
            )


def test_the_attempt_cookie_belongs_to_this_host_only(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A sibling domain cannot plant an attempt: browsers keep __Host- cookies host-only."""
    with _server(monkeypatch, tmp_path) as (client, _fakes):
        started = client.get("/api/auth/sso/company/start")

        cookie = started.headers["set-cookie"]
        assert cookie.startswith("__Host-cognis-sso=")
        attributes = {part.strip().lower() for part in cookie.split(";")[1:]}
        assert {"secure", "httponly", "path=/", "samesite=lax"} <= attributes
        assert not [part for part in attributes if part.startswith("domain=")]


def test_a_code_too_long_for_a_browser_cookie_fails_visibly(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with _server(monkeypatch, tmp_path) as (client, _fakes):
        url = _start(client, return_to="/" + "x" * 1000)

        landing = client.get(
            "/api/auth/sso/company/callback",
            params={"code": "c" * 4000, "state": _state_of(url)},
        )

        assert landing.headers["location"] == (
            "/login?sso=failed&provider=company&reason=unavailable&returnTo=%2F" + "x" * 1000
        )
        assert client.cookies.get(COOKIE_NAME) is None


def test_finishing_is_limited_per_client_address(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with _server(monkeypatch, tmp_path) as (client, fakes):
        _add_user(client, password=False)
        logins = client.app.state.sso_logins
        client.app.state.sso_logins = SsoLogins(
            logins.providers,
            logins.sealer,
            RequestRateLimiter(write_requests_per_minute=2),
        )

        assert _sign_in(client, fakes).status_code == 200
        assert _sign_in(client, fakes).status_code == 200
        limited = _sign_in(client, fakes)
        assert (limited.status_code, limited.json()["error"]["code"]) == (429, "rate_limited")
        assert len(fakes.company.token_requests) == 2


def test_a_native_app_gets_the_result_bound_to_its_secret(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with _server(monkeypatch, tmp_path) as (client, fakes):
        _add_user(client, password=False)
        secret = secrets.token_urlsafe(32)

        # Without a challenge a native attempt does not start, and ends the app's session.
        bare = client.get("/api/auth/sso/company/start", params={"client": "native"})
        assert bare.headers["location"] == "cognis-sso://done?error=failed"

        def result() -> str:
            url = _start(client, client="native", handoff=challenge_of(secret))
            landing = _return(client, fakes, url).headers["location"]
            assert landing.startswith("cognis-sso://done?result=")
            # The app's web authentication session keeps nothing for a browser.
            assert client.cookies.get(COOKIE_NAME) is None
            return parse_qs(urlsplit(landing).query)["result"][0]

        # The result alone, or with another secret, opens nothing.
        for wrong in (None, secrets.token_urlsafe(32)):
            refused = client.post(
                "/api/auth/sso/finish",
                json={"result": result(), "secret": wrong, "mode": "native"},
            )
            assert (refused.status_code, refused.json()["error"]["code"]) == (409, "expired")
        # Another website cannot get a browser signed in with a result it obtained itself.
        elsewhere = client.post(
            "/api/auth/sso/finish",
            json={"result": result(), "secret": secret},
            headers={"Origin": "https://evil.example.com"},
        )
        assert (elsewhere.status_code, client.cookies.get(SESSION_COOKIE)) == (403, None)
        assert fakes.company.token_requests == []

        # With its secret, from no web page at all: tokens for the app itself.
        native = client.post(
            "/api/auth/sso/finish", json={"result": result(), "secret": secret, "mode": "native"}
        )
        assert native.status_code == 200, native.text
        body = native.json()
        assert (body["status"], body["user"]["email"]) == ("authenticated", "ada@example.com")
        assert body["token"] and body["refresh_token"]
        assert client.cookies.get(SESSION_COOKIE) is None

        # The app's own web view takes a browser session instead.
        browser = client.post(
            "/api/auth/sso/finish",
            json={"result": result(), "secret": secret},
            headers=OWN_PAGE,
        )
        assert browser.status_code == 200
        assert client.cookies.get(SESSION_COOKIE)

        # Provider failures end the app's session with a reason it can show.
        url = _start(client, client="native", handoff=challenge_of(secret))
        cancelled = client.get(
            "/api/auth/sso/company/callback",
            params={"state": _state_of(url), "error": "access_denied"},
        )
        assert cancelled.headers["location"] == "cognis-sso://done?error=cancelled"


def test_unlinking_signs_the_account_out_and_keeps_a_way_in(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with _server(monkeypatch, tmp_path) as (client, fakes):
        _add_user(client, password=False)
        assert _sign_in(client, fakes).status_code == 200

        # The only way into an account without a password stays.
        last = client.delete("/api/auth/sso/company/link")
        assert (last.status_code, last.json()["error"]["code"]) == (409, "last_sign_in_method")

        # GitHub knows the same verified address: the account links it at the first sign-in.
        client.cookies.clear()
        assert _sign_in(client, fakes, "github").json()["user"]["email"] == "ada@example.com"
        assert _links(client) == [
            ("company", "subject-1", "ada@example.com"),
            ("github", "4242", "ada@example.com"),
        ]
        session = client.cookies.get(SESSION_COOKIE)

        removed = client.delete("/api/auth/sso/company/link")
        assert removed.status_code == 200, removed.text
        assert _links(client) == [("github", "4242", "ada@example.com")]
        # Unlinking ended every session of the account, this one too.
        client.cookies.clear()
        client.cookies.set(SESSION_COOKIE, str(session), domain="cognis.example.com")
        assert client.get("/api/auth/me").status_code == 401


def test_an_administrator_sees_creates_and_unlinks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with _server(monkeypatch, tmp_path) as (client, fakes):
        _add_user(client, "admin@example.com", role="admin")
        _add_user(client, password=False)
        assert _sign_in(client, fakes).status_code == 200
        ada_session = client.cookies.get(SESSION_COOKIE)

        # Removing somebody else's link is an administrator's decision.
        assert client.delete("/api/v1/admin/users/ada@example.com/sso/company").status_code == 403

        client.cookies.clear()
        assert _password_login(client, "admin@example.com").status_code == 200
        users = {user["email"]: user for user in client.get("/api/v1/admin/users").json()["items"]}
        assert users["ada@example.com"]["has_password"] is False
        assert [link["provider"] for link in users["ada@example.com"]["sso_identities"]] == [
            "company"
        ]
        assert users["admin@example.com"]["sso_identities"] == []

        # An account for someone who arrives through single sign-on.
        created = client.post("/api/v1/admin/users", json={"email": "grace@example.com"})
        assert created.status_code == 201
        assert (created.json()["has_password"], created.json()["sso_identities"]) == (False, [])

        removed = client.delete("/api/v1/admin/users/ada@example.com/sso/company")
        assert removed.status_code == 200
        assert removed.json()["sso_identities"] == []
        assert client.delete("/api/v1/admin/users/ada@example.com/sso/company").status_code == 404

        # The sessions of the unlinked account ended with the link.
        client.cookies.clear()
        client.cookies.set(SESSION_COOKIE, str(ada_session), domain="cognis.example.com")
        assert client.get("/api/auth/me").status_code == 401
        # Its next sign-in by verified email links it again.
        client.cookies.clear()
        assert _sign_in(client, fakes).json()["user"]["email"] == "ada@example.com"


def test_a_concurrent_first_sign_in_is_resolved_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Two replicas link one identity at once: the loser signs in to the winner's link."""
    with _server(monkeypatch, tmp_path) as (client, fakes):
        _add_user(client, password=False)
        identity_for = sso_login.identity_for
        looked = 0

        async def stale_read(session: Any, **key: str) -> Any:
            nonlocal looked
            looked += 1
            if looked > 1:
                return await identity_for(session, **key)
            # The other replica links the identity right after this one looked for it.
            async with client.app.state.session_factory() as winner:
                await sso_login.create_identity(
                    winner,
                    provider_id="company",
                    user_email="ada@example.com",
                    provider_email=None,
                    signed_in=True,
                    **key,
                )
                await winner.commit()
            return None

        monkeypatch.setattr(sso_login, "identity_for", stale_read)

        assert _sign_in(client, fakes).json()["user"]["email"] == "ada@example.com"
        assert _links(client) == [("company", "subject-1", "ada@example.com")]


def test_a_concurrent_first_sign_in_that_creates_the_account_is_resolved_again(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    with _server(monkeypatch, tmp_path) as (client, fakes):
        _set(client, "security.sso_auto_provision_domains", ["example.com"])
        users_with_email = sso_login.users_with_email
        looked = 0

        async def stale_read(session: Any, email: str) -> Any:
            nonlocal looked
            looked += 1
            if looked > 1:
                return await users_with_email(session, email)
            # The other replica creates and links the account right after this one looked.
            async with client.app.state.session_factory() as winner:
                await create_user(winner, email="ada@example.com", name="Ada", password_hash=None)
                await sso_login.create_identity(
                    winner,
                    provider_id="company",
                    issuer=ISSUER,
                    subject="subject-1",
                    user_email="ada@example.com",
                    provider_email=None,
                    signed_in=True,
                )
                await winner.commit()
            return []

        monkeypatch.setattr(sso_login, "users_with_email", stale_read)

        signed_in = _sign_in(client, fakes)

        assert signed_in.status_code == 200, signed_in.text
        assert signed_in.json()["user"]["email"] == "ada@example.com"
        assert _links(client) == [("company", "subject-1", "ada@example.com")]


def test_diagnostics_report_each_provider(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    with _server(monkeypatch, tmp_path) as (client, fakes):
        _add_user(client, "admin@example.com", role="admin")
        assert _password_login(client, "admin@example.com").status_code == 200
        fakes.company.discovery_status = 503
        client.get("/api/auth/sso/company/start")

        config = client.get("/api/v1/system/diagnostics").json()["config"]

        assert config["sso_providers"] == [
            {"id": "company", "type": "oidc", "status": "unhealthy", "error": "discovery_failed"},
            {"id": "github", "type": "github", "status": "unknown", "error": None},
        ]
