"""Two applications and a browser for the sign-in with the home instance.

``a`` is where people sign in, ``k`` is the home of some of them. Both have an account
``karel@example.com`` with the username ``karel``, so that anything that matched by email or
username would be noticed.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pyotp
import pytest

from cognis.security import RequestRateLimiter
from cognis.store.queries import create_user, update_user
from tests.unit.test_federation_transport import Authority
from tests.unit.test_federation_two_instances import Application, private_database, trust

PASSWORD = "a synthetic password"
LOGIN = "/api/auth/home-login"


async def move_in(home: Application, *usernames: str) -> None:
    """Give people an account with a password, or a password to those who have an account."""
    password_hash = home.app.state.password_hasher.hash(PASSWORD)
    async with home.app.state.session_factory() as session:
        for username in usernames:
            email = f"{username}@example.com"
            if await update_user(session, email, password_hash=password_hash) is None:
                await create_user(session, email, username.title(), password_hash)
                await update_user(session, email, username=username)
        await session.commit()


@dataclass
class Homes:
    """Both applications, and the controllers of ``a`` that a load balancer would use."""

    a: Application
    k: Application
    controllers: list[Application]
    # How long each failed sign-in would have waited. Nobody waits in tests.
    waited: list[float] = field(default_factory=list)

    async def prepare(self) -> None:
        """Let people move in, and make failures quick."""
        await move_in(self.a, "admin", "karel", "alice")
        await move_in(self.k, "admin", "karel", "mallory")

        async def sleep(seconds: float) -> None:
            self.waited.append(seconds)

        for controller in self.controllers:
            state = controller.app.state
            state.home_logins = replace(state.home_logins, sleep=sleep)
        self.limit_returns(1000)

    def limit_returns(self, per_minute: int) -> None:
        """Let each client bring back that many sign-ins per minute, starting now."""
        for controller in self.controllers:
            state = controller.app.state
            limiter = RequestRateLimiter(write_requests_per_minute=per_minute)
            state.home_logins = replace(state.home_logins, returns=limiter)

    def handle(self, username: str) -> str:
        """The handle of somebody on ``k``."""
        return f"@{username}@{self.k.origin.removeprefix('https://')}"

    def browser(self) -> Browser:
        return Browser(self)


class Browser:
    """A browser of one person: it keeps cookies per instance and opens addresses."""

    def __init__(self, homes: Homes) -> None:
        self.homes = homes
        self._clients: dict[str, httpx.AsyncClient] = {}
        # Which controller of ``a`` answers next.
        self._turn = 0
        self.visited: list[str] = []

    async def aclose(self) -> None:
        for client in self._clients.values():
            await client.aclose()

    async def open(
        self, method: str, address: str, *, origin: str | None = None, **options: Any
    ) -> httpx.Response:
        """Send a request to an address of either instance, as a page of that instance does."""
        parts = urlsplit(address)
        site = f"https://{parts.netloc}"
        homes = self.homes
        if site == homes.a.origin:
            server = homes.controllers[self._turn % len(homes.controllers)]
            self._turn += 1
        else:
            assert site == homes.k.origin, address
            server = homes.k
        client = self._clients.setdefault(site, httpx.AsyncClient(verify=False, timeout=60))
        self.visited.append(address)
        target = f"{parts.path}?{parts.query}" if parts.query else parts.path
        headers = {} if method == "GET" else {"Origin": origin or site}
        return await client.request(
            method, f"https://127.0.0.1:{server.port}{target}", headers=headers, **options
        )

    async def post(self, home: Application, path: str, body: Any = None) -> httpx.Response:
        return await self.open("POST", f"{home.origin}{path}", json=body or {})

    async def get(self, home: Application, path: str) -> httpx.Response:
        return await self.open("GET", f"{home.origin}{path}")

    def cookie(self, home: Application, name: str) -> str | None:
        client = self._clients.get(home.origin)
        return client.cookies.get(name) if client else None

    async def sign_in(self, home: Application, username: str) -> None:
        """Sign in with the password."""
        answer = await self.post(
            home, "/api/auth/login", {"email": f"{username}@example.com", "password": PASSWORD}
        )
        assert answer.json().get("user", {}).get("email") == f"{username}@example.com"

    async def who(self, home: Application) -> str | None:
        """Return the account that is signed in."""
        answer = await self.get(home, "/api/auth/me")
        return answer.json()["email"] if answer.status_code == 200 else None

    # --- The steps of a sign-in with the home instance ---

    async def start(self, home: str | None = None) -> str:
        """Type the home instance on the sign-in page, and get the address there."""
        typed = home or self.homes.k.origin.removeprefix("https://")
        answer = await self.post(self.homes.a, f"{LOGIN}/start", {"home": typed})
        assert answer.status_code == 200, answer.text
        return answer.json()["authorization_url"]

    async def start_link(self, username: str = "karel", code: str | None = None) -> httpx.Response:
        body = {"home": self.homes.handle(username), "current_password": PASSWORD, "code": code}
        return await self.post(self.homes.a, f"{LOGIN}/link", body)

    async def agree(self, address: str, *, approved: bool = True) -> str:
        """Open the consent page of the home instance, and get the address back."""
        arrived = await self.open("GET", address)
        assert (arrived.status_code, arrived.headers["location"]) == (303, "/home-login")
        question = await self.get(self.homes.k, f"{LOGIN}/request")
        assert question.status_code == 200, question.text
        assert question.json()["instance"] == self.homes.a.origin.removeprefix("https://")
        answer = await self.post(
            self.homes.k,
            f"{LOGIN}/request",
            {
                **{name: question.json()[name] for name in ("request_id", "account", "handle")},
                "approved": approved,
            },
        )
        assert answer.status_code == 200, answer.text
        return answer.json()["redirect_to"]

    async def come_back(self, address: str) -> str:
        """Open the address that leads back, and return where the web app goes on."""
        answer = await self.open("GET", address)
        assert answer.status_code == 303, answer.text
        return answer.headers["location"]

    async def finish(self) -> httpx.Response:
        return await self.post(self.homes.a, f"{LOGIN}/finish")

    async def finish_link(self) -> httpx.Response:
        return await self.post(self.homes.a, f"{LOGIN}/link/finish")

    async def sign_in_with_home(self, home: str | None = None) -> httpx.Response:
        """Take all steps. The person has to be signed in at home."""
        address = await self.agree(await self.start(home))
        assert (await self.come_back(address)).startswith("/login?home=return")
        return await self.finish()

    async def link(self, username: str = "karel", code: str | None = None) -> httpx.Response:
        """Link the home identity to the account that is signed in here."""
        started = await self.start_link(username, code)
        assert started.status_code == 200, started.text
        address = await self.agree(started.json()["authorization_url"])
        assert await self.come_back(address) == "/settings?tab=account&home=return"
        return await self.finish_link()


async def enable_second_factor(browser: Browser) -> list[str]:
    """Enable TOTP for whoever is signed in at ``a``, which signs the account out.

    Returns recovery codes, because each time-based code works once in 30 seconds.
    """
    a = browser.homes.a
    started = await browser.post(a, "/api/auth/mfa/enroll/start", {"current_password": PASSWORD})
    code = pyotp.TOTP(started.json()["secret"]).now()
    confirmed = await browser.post(
        a,
        "/api/auth/mfa/enroll/confirm",
        {"challenge_token": started.json()["challenge_token"], "code": code},
    )
    assert confirmed.status_code == 200, confirmed.text
    codes: list[str] = confirmed.json()["recovery_codes"]
    return codes


def parameters(address: str) -> dict[str, str]:
    """Return the query of an address."""
    return {name: value for name, [value] in parse_qs(urlsplit(address).query).items()}


@asynccontextmanager
async def two_homes(
    backend: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    authority: Authority,
    *,
    controllers: int = 1,
) -> AsyncIterator[Homes]:
    """Run ``a``, with several controllers if wanted, and ``k``."""
    trust(monkeypatch, authority)
    async with AsyncExitStack() as stack:
        applications: list[Application] = []
        for name in ("a", "k"):
            monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path / name))
            if backend == "postgres":
                url = await stack.enter_async_context(private_database())
                monkeypatch.setenv("DATABASE_URL", url)
            first = Application(name, "karel", authority, monkeypatch)
            applications.append(first)
            if name == "a":
                applications.extend(
                    Application(name, "karel", authority, monkeypatch, beside=first)
                    for _ in range(controllers - 1)
                )
        # One after the other, because controllers of one instance share their files.
        for application in applications:
            await stack.enter_async_context(application.running())
        *of_a, k = applications
        homes = Homes(of_a[0], k, of_a)
        await homes.prepare()
        yield homes
        for application in applications:
            await application.federation.runtime.client.aclose()
