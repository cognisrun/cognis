"""Signing in with the home instance: two applications, real TLS and a browser between them."""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import json
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx
import pyotp
import pytest
from sqlalchemy import func, select, update

from cognis.core.federation.discovery import DISCOVERY_PATH
from cognis.core.federation.gate import FederationGate
from cognis.core.federation.home_links import unlink_home
from cognis.core.federation.home_login import RETURNS_PER_MINUTE, HomeLogins, LoginReturn
from cognis.core.federation.identity import canonicalize_origin
from cognis.core.federation.key_source import RemoteKeySource
from cognis.core.federation.login_protocol import (
    AUTHORIZE_PATH,
    CALLBACK_PATH,
    CLIENT_TOKEN_TYPE,
    ID_TOKEN_TYPE,
    TOKEN_PATH,
    CodeExchange,
    code_challenge,
    new_secret,
)
from cognis.core.federation.login_provider import PendingRequest
from cognis.core.federation.policy import FederationPolicy
from cognis.core.federation.sealed import Sealer
from cognis.core.federation.tokens import RequestSigner
from cognis.core.federation.transport import FederationResponse, FederationUnreachableError
from cognis.core.federation.wire import encode_base64url
from cognis.core.user_deletion import delete_user_data
from cognis.mfa import get_live_challenge, revoke_user_auth_sessions
from cognis.store.federation_models import (
    FederationHomeLinkRow,
    FederationInstanceRow,
    FederationLoginCodeRow,
)
from cognis.store.models import MfaChallenge, Setting, User
from cognis.store.queries import disable_user, enable_user
from tests.unit.home_login_env import (
    LOGIN,
    PASSWORD,
    Browser,
    Homes,
    enable_second_factor,
    move_in,
    parameters,
    two_homes,
)
from tests.unit.test_federation_app import Sender
from tests.unit.test_federation_transport import Authority
from tests.unit.test_federation_two_instances import ADMIN, Application

both_databases = pytest.mark.parametrize("backend", ["sqlite", "postgres"])
KAREL = "karel@example.com"
FAILED = 401


@pytest.fixture
async def homes(
    backend: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[Homes]:
    async with two_homes(backend, tmp_path, monkeypatch, Authority(tmp_path)) as opened:
        yield opened


@pytest.fixture
async def new_browser(homes: Homes) -> AsyncIterator[Callable[[], Browser]]:
    opened: list[Browser] = []

    def open_browser() -> Browser:
        opened.append(homes.browser())
        return opened[-1]

    yield open_browser
    for browser in opened:
        await browser.aclose()


async def linked_browser(homes: Homes, browser: Browser) -> Browser:
    """Trust the home instance, link karel, and leave the browser signed in only there."""
    await homes.a.manage("trust", origin=homes.k.origin)
    await browser.sign_in(homes.a, "karel")
    await browser.sign_in(homes.k, "karel")
    assert (await browser.link()).status_code == 200
    await browser.post(homes.a, "/api/auth/logout")
    assert await browser.who(homes.a) is None
    return browser


def failed(answer: httpx.Response) -> bool:
    """Whether a sign-in failed without telling why."""
    return (answer.status_code, answer.json()["error"]["code"]) == (FAILED, "home_login_failed")


async def links(home: Application) -> dict[str, str]:
    """Every linked account and the name that it is linked to."""
    async with home.app.state.session_factory() as session:
        rows = await session.scalars(select(FederationHomeLinkRow))
        return {row.user_email: row.username for row in rows}


async def account(home: Application, email: str) -> User:
    async with home.app.state.session_factory() as session:
        user = await session.get(User, email)
    assert user is not None
    return user


async def count(home: Application, table: Any) -> int:
    async with home.app.state.session_factory() as session:
        return await session.scalar(select(func.count()).select_from(table)) or 0


# --- The story ---


@both_databases
async def test_a_person_signs_in_with_their_home_instance(
    homes: Homes, new_browser: Callable[[], Browser], caplog: pytest.LogCaptureFixture
) -> None:
    a, k = homes.a, homes.k
    # At the lowest level everywhere but in the libraries that log each SQL parameter.
    caplog.set_level(logging.INFO)
    caplog.set_level(logging.DEBUG, logger="cognis")
    karel = new_browser()

    async def offered() -> Any:
        health = await karel.get(a, "/api/health")
        return health.json()["federation"]["home_login_origin"]

    # Nobody may vouch for anybody until an administrator says so.
    assert await offered() is None
    assert (
        await karel.post(a, f"{LOGIN}/start", {"home": homes.handle("karel")})
    ).status_code == 404
    await a.manage("trust", origin=k.origin)
    assert await offered() == a.origin

    # The same email and the same username on both sides are no link.
    await karel.sign_in(k, "karel")
    assert failed(await karel.sign_in_with_home(homes.handle("karel")))
    assert await karel.who(a) is None
    users_before = await count(a, User)

    # Linking needs the account's password, and changes only how karel signs in.
    await karel.sign_in(a, "karel")
    before = await account(a, KAREL)
    wrong = {"home": homes.handle("karel"), "current_password": "not the password"}
    assert (await karel.post(a, f"{LOGIN}/link", wrong)).status_code == 403
    incomplete = await karel.post(a, f"{LOGIN}/link", {"current_password": PASSWORD})
    assert incomplete.status_code == 422
    assert PASSWORD not in incomplete.text
    linked = await karel.link()
    assert (linked.status_code, linked.json()) == (200, {"home_identity": homes.handle("karel")})
    assert (await karel.get(a, "/api/auth/me")).json()["home_identity"] == homes.handle("karel")
    # The other instance now knows this name, so it stays karel's there.
    assert (await account(k, KAREL)).username_locked_at is not None

    # From now on the home instance replaces the password, by handle or by host.
    await karel.post(a, "/api/auth/logout")
    host = k.origin.removeprefix("https://")
    for typed in (homes.handle("karel"), host, f"https://{host.upper()}/", f"karel@{host}"):
        answer = await karel.sign_in_with_home(typed)
        assert (answer.status_code, answer.json()["user"]["email"]) == (200, KAREL)
        assert await karel.who(a) == KAREL
        await karel.post(a, "/api/auth/logout")
        assert await karel.who(a) is None
    # The password still works too.
    await karel.sign_in(a, "karel")
    after = await account(a, KAREL)
    assert (after.role, after.name, after.username) == (before.role, before.name, before.username)
    assert await count(a, User) == users_before
    assert await count(k, FederationLoginCodeRow) == 0

    # An administrator sees the link, cannot make one, and can end it.
    admin = new_browser()
    await admin.sign_in(a, "admin")
    listed = (await admin.get(a, "/api/v1/admin/users")).json()["items"]
    assert {user["email"]: user["home_identity"] for user in listed} == {
        ADMIN: None,
        "alice@example.com": None,
        KAREL: homes.handle("karel"),
    }
    path = "/api/v1/admin/users/alice@example.com"
    for value in (homes.handle("mallory"), ""):
        refused = await admin.open("PATCH", f"{a.origin}{path}", json={"home_identity": value})
        assert refused.status_code == 422
    assert await links(a) == {KAREL: "karel"}

    # A key that leaked cannot change how anybody signs in, not even an administrator's.
    for browser, target in ((karel, "/api/auth/me"), (admin, f"/api/v1/admin/users/{KAREL}")):
        created = await browser.post(a, "/api/v1/auth/api-keys", {"name": "synthetic"})
        headers = {"X-API-Key": created.json()["api_key"]}
        async with httpx.AsyncClient(verify=False, headers=headers) as client:
            address = f"https://127.0.0.1:{a.port}"
            assert (await client.get(f"{address}/api/auth/me")).status_code == 200
            refused = await client.patch(f"{address}{target}", json={"home_identity": None})
        assert refused.status_code == 403
    assert await links(a) == {KAREL: "karel"}

    # Nothing secret was written to the log, whatever its level.
    secrets = {PASSWORD, "not the password"}
    for address in karel.visited:
        for name in ("code", "state", "nonce", "code_challenge"):
            if (value := parameters(address).get(name)) is not None:
                secrets.add(value)
    assert len(secrets) > 10
    # The browser of this test logs its own requests, through httpx.
    records = [record for record in caplog.records if record.name != "httpx"]
    assert {record.name.partition(".")[0] for record in records} >= {"cognis"}
    log = "\n".join(f"{record.getMessage()} {vars(record)}" for record in records)
    assert not [secret for secret in secrets if secret in log]


@both_databases
async def test_the_second_factor_stays_with_the_account(
    homes: Homes, new_browser: Callable[[], Browser]
) -> None:
    a = homes.a
    karel = new_browser()
    await linked_browser(homes, karel)
    await karel.sign_in(a, "karel")
    codes = await enable_second_factor(karel)

    async def verify(answer: httpx.Response, code: str) -> httpx.Response:
        body = {"challenge_token": answer.json()["challenge_token"], "code": code}
        return await karel.post(a, "/api/auth/mfa/verify", body)

    asked = await karel.sign_in_with_home()
    assert (asked.status_code, asked.json()["status"]) == (200, "mfa_required")
    assert await karel.who(a) is None
    # What an older controller beside this one looks for. It would not check the trust.
    async with a.app.state.session_factory() as session:
        token = asked.json()["challenge_token"]
        known = {"login_verify", "login_setup", "account_setup"}
        assert await get_live_challenge(session, token, purposes=known) is None
    assert (await verify(asked, "000000")).status_code == 401
    assert (await verify(asked, codes.pop())).json()["user"]["email"] == KAREL
    assert await karel.who(a) == KAREL

    # Linking asks for it as well.
    unlink = await karel.open("PATCH", f"{a.origin}/api/auth/me", json={"home_identity": None})
    assert (unlink.status_code, unlink.json()["home_identity"]) == (200, None)
    signed_in = await karel.post(a, "/api/auth/login", {"email": KAREL, "password": PASSWORD})
    await verify(signed_in, codes.pop())
    for code in (None, "", "000000"):
        assert (await karel.start_link(code=code)).status_code == 403
    assert (await karel.link(code=codes.pop())).status_code == 200

    # Where this instance requires one, the home instance does not replace that either.
    alice = new_browser()
    async with a.app.state.session_factory() as session:
        await session.merge(
            Setting(key="security.mfa_policy", category="security", value="required")
        )
        await session.execute(update(FederationHomeLinkRow).values(user_email="alice@example.com"))
        await session.commit()
    await alice.sign_in(homes.k, "karel")
    asked = await alice.sign_in_with_home()
    assert (asked.status_code, asked.json()["status"]) == (200, "mfa_setup_required")
    assert await alice.who(a) is None
    challenge = {"challenge_token": asked.json()["challenge_token"]}
    setup = await alice.post(a, "/api/auth/mfa/setup/start", challenge)
    code = pyotp.TOTP(setup.json()["secret"]).now()
    enrolled = await alice.post(a, "/api/auth/mfa/setup/confirm", {**challenge, "code": code})
    assert enrolled.json()["user"]["email"] == "alice@example.com"
    assert await alice.who(a) == "alice@example.com"


@both_databases
async def test_any_controller_goes_on_with_a_sign_in(
    backend: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with two_homes(
        backend, tmp_path, monkeypatch, Authority(tmp_path), controllers=2
    ) as homes:
        karel = homes.browser()
        try:
            await linked_browser(homes, karel)
            for _ in range(2):
                asked = len(karel.visited)
                assert (await karel.sign_in_with_home()).json()["user"]["email"] == KAREL
                # Three requests to ``a`` in turn: start, return and finish.
                of_a = [url for url in karel.visited[asked:] if url.startswith(homes.a.origin)]
                assert len(of_a) == 3
                assert await karel.who(homes.a) == KAREL
        finally:
            await karel.aclose()


def test_a_browser_keeps_a_step_that_only_this_instance_opens_and_only_in_time() -> None:
    now = [1_000_000.0]
    sealer = Sealer(b"s" * 32, clock=lambda: now[0])
    kept = PendingRequest(
        expires_at=sealer.expiry(60),
        request_id="q",
        client="https://a.example.org",
        state="a state",
        nonce="n",
        challenge="c",
    )
    sealed = sealer.seal(kept)
    assert sealer.open(PendingRequest, sealed) == kept
    assert "a state" not in sealed
    # Two of the same step have nothing in common.
    assert sealer.seal(kept) != sealed
    changed = sealed[:-6] + ("A" if sealed[-6] != "A" else "B") + sealed[-5:]
    for value in (None, "", "x", "not base64!", sealed[:-1], changed):
        assert sealer.open(PendingRequest, value) is None
    assert sealer.open(LoginReturn, sealed) is None

    class Lookalike(PendingRequest):
        """Another kind of step that happens to have the same fields."""

    assert sealer.open(Lookalike, sealed) is None
    assert Sealer(b"t" * 32, clock=lambda: now[0]).open(PendingRequest, sealed) is None
    now[0] += 59
    assert sealer.open(PendingRequest, sealed) == kept
    now[0] += 1
    assert sealer.open(PendingRequest, sealed) is None


# --- Taking over an account ---


@both_databases
async def test_a_sign_in_belongs_to_the_browser_and_the_person_that_began_it(
    homes: Homes, new_browser: Callable[[], Browser]
) -> None:
    a, k = homes.a, homes.k
    karel = await linked_browser(homes, new_browser())
    mallory, victim = new_browser(), new_browser()
    await a.manage("trust", origin=k.origin)
    await mallory.sign_in(a, "alice")
    await mallory.sign_in(k, "mallory")
    assert (await mallory.link("mallory")).status_code == 200
    await mallory.post(a, "/api/auth/logout")

    # A prepared link: mallory's own answer, opened by somebody else, with and without a
    # sign-in of their own under way.
    prepared = await mallory.agree(await mallory.start())
    assert await victim.come_back(prepared) == "/login?home=failed"
    assert (await victim.finish()).status_code == 409
    own = await victim.start()
    assert await victim.come_back(prepared) == "/login?home=failed"
    await victim.sign_in(k, "karel")
    assert (await victim.come_back(await victim.agree(own))).startswith("/login?home=return")
    assert (await victim.finish()).json()["user"]["email"] == KAREL
    await victim.post(a, "/api/auth/logout")

    # A stolen code: karel's code in a sign-in of mallory. The challenge does not fit.
    stolen = parameters(await karel.agree(await karel.start()))["code"]
    mine = parameters(await mallory.agree(await mallory.start()))
    swapped = f"{a.origin}{CALLBACK_PATH}?{urlencode({**mine, 'code': stolen})}"
    assert (await mallory.come_back(swapped)).startswith("/login?home=return")
    assert failed(await mallory.finish())
    assert await mallory.who(a) is None

    # The same answer twice: the browser forgot it, and a copy of what it kept is worth
    # nothing, because the home instance forgot the code.
    address = await karel.agree(await karel.start())
    await karel.come_back(address)
    kept = karel.cookie(a, "__Host-cognis-home-login")
    assert (await karel.finish()).status_code == 200
    await karel.post(a, "/api/auth/logout")
    assert await karel.come_back(address) == "/login?home=failed"
    assert (await karel.finish()).status_code == 409
    copied = await mallory.open(
        "POST", f"{a.origin}{LOGIN}/finish", cookies={"__Host-cognis-home-login": kept}
    )
    assert failed(copied)

    # Another issuer than the one that was asked (RFC 9207), or none.
    answer = parameters(await karel.agree(await karel.start()))
    for issuer in ({"iss": "https://c.example.org"}, {"iss": a.origin}, {"iss": ""}, {}):
        fields = {name: value for name, value in answer.items() if name != "iss"}
        mixed = f"{a.origin}{CALLBACK_PATH}?{urlencode({**fields, **issuer})}"
        assert await karel.come_back(mixed) == "/login?home=failed"
    # The attempt itself is still fine.
    await karel.come_back(f"{a.origin}{CALLBACK_PATH}?{urlencode(answer)}")
    assert (await karel.finish()).status_code == 200

    # Another website cannot start or finish anything in this browser.
    for path in ("start", "finish", "link", "link/finish"):
        foreign = await karel.open(
            "POST",
            f"{a.origin}{LOGIN}/{path}",
            origin="https://c.example.org",
            json={"home": homes.handle("karel"), "current_password": PASSWORD},
        )
        assert (foreign.status_code, foreign.json()["error"]["code"]) == (403, "wrong_address")

    # Who typed a handle gets that person or nobody.
    address = await mallory.agree(await mallory.start(homes.handle("karel")))
    await mallory.come_back(address)
    assert failed(await mallory.finish())
    assert await links(a) == {KAREL: "karel", "alice@example.com": "mallory"}


@both_databases
async def test_nobody_gets_a_foreign_identity_linked(
    homes: Homes, new_browser: Callable[[], Browser]
) -> None:
    a, k = homes.a, homes.k
    await a.manage("trust", origin=k.origin)
    karel, alice, mallory = new_browser(), new_browser(), new_browser()
    await karel.sign_in(a, "karel")
    await karel.sign_in(k, "karel")
    await alice.sign_in(a, "alice")
    await alice.sign_in(k, "karel")

    # The browser is signed in at home as somebody else than karel typed.
    await mallory.sign_in(a, "karel")
    await mallory.sign_in(k, "mallory")
    differs = await mallory.link("karel")
    assert (differs.status_code, differs.json()["error"]["code"]) == (409, "home_identity_differs")

    # An answer for linking neither signs in, nor links for whoever is signed in by then.
    started = (await karel.start_link()).json()["authorization_url"]
    await karel.come_back(await karel.agree(started))
    assert (await karel.finish()).status_code == 409
    started = (await karel.start_link()).json()["authorization_url"]
    await karel.come_back(await karel.agree(started))
    await karel.sign_in(a, "alice")
    assert (await karel.finish_link()).json()["error"]["code"] == "home_login_expired"
    await karel.sign_in(a, "karel")
    # The answer of a sign-in does not link either.
    await karel.come_back(await karel.agree(await karel.start()))
    assert (await karel.finish_link()).status_code == 409
    assert await links(a) == {}

    # Two accounts link the same identity at the same moment: one gets it.
    for browser in (karel, alice):
        started = (await browser.start_link()).json()["authorization_url"]
        await browser.come_back(await browser.agree(started))
    answers = await asyncio.gather(karel.finish_link(), alice.finish_link())
    assert sorted(answer.status_code for answer in answers) == [200, 409]
    [refused] = [answer for answer in answers if answer.status_code == 409]
    assert refused.json()["error"]["code"] == "home_identity_taken"
    assert list((await links(a)).values()) == ["karel"]

    # And an account has only one.
    [owner] = [b for b, answer in zip((karel, alice), answers, strict=True) if answer.is_success]
    await owner.sign_in(k, "mallory")
    second = await owner.link("mallory")
    assert (second.status_code, second.json()["error"]["code"]) == (409, "home_identity_exists")
    assert list((await links(a)).values()) == ["karel"]


# --- Ending it ---


@both_databases
async def test_every_way_to_end_it_also_ends_what_is_under_way(
    homes: Homes, new_browser: Callable[[], Browser]
) -> None:
    a, k = homes.a, homes.k
    karel = await linked_browser(homes, new_browser())
    admin = new_browser()
    await admin.sign_in(a, "admin")

    async def person(home: Application, change: Any, *arguments: Any) -> None:
        async with home.app.state.session_factory() as session:
            await change(session, KAREL, *arguments)
            await session.commit()

    async def under_way() -> None:
        assert (await karel.come_back(await karel.agree(await karel.start()))).startswith(
            "/login?home=return"
        )

    ends: list[tuple[str, Callable[[], Awaitable[Any]], Callable[[], Awaitable[Any]]]] = [
        (
            "a blocks",
            lambda: a.manage("block", origin=k.origin),
            lambda: a.manage("unblock", origin=k.origin),
        ),
        (
            "a ends trust",
            lambda: a.manage("untrust", origin=k.origin),
            lambda: a.manage("trust", origin=k.origin),
        ),
        (
            "a turns off",
            lambda: a.manage("set_mode", mode="off"),
            lambda: a.manage("set_mode", mode="open"),
        ),
        (
            "k blocks",
            lambda: k.manage("block", origin=a.origin),
            lambda: k.manage("unblock", origin=a.origin),
        ),
        (
            "k turns off",
            lambda: k.manage("set_mode", mode="off"),
            lambda: k.manage("set_mode", mode="open"),
        ),
        (
            "the account here is disabled",
            lambda: person(a, disable_user, ADMIN),
            lambda: person(a, enable_user),
        ),
        (
            "the account at home is disabled",
            lambda: person(k, disable_user, ADMIN),
            lambda: person(k, enable_user),
        ),
    ]
    # Trust in somebody else keeps the option on the page while ``k`` is not trusted.
    await a.manage("trust", origin="https://c.example.org")
    for name, end, resume in ends:
        await under_way()
        await end()
        answer = await karel.finish()
        assert answer.status_code == 404 if name == "a turns off" else failed(answer), name
        assert await karel.who(a) is None, name
        if name not in (
            "k blocks",
            "k turns off",
            "a turns off",
            "the account at home is disabled",
        ):
            assert failed(await karel.sign_in_with_home()), name
        await resume()
        assert (await karel.sign_in_with_home()).status_code == 200, name
        await karel.post(a, "/api/auth/logout")

    # Unlinking ends it for good, with every session, whoever does it.
    path = f"{a.origin}/api/v1/admin/users/{KAREL}"
    for unlinker in ("karel", "admin"):
        await under_way()
        other = new_browser()
        await other.sign_in(a, "karel")
        if unlinker == "karel":
            answer = await other.open(
                "PATCH", f"{a.origin}/api/auth/me", json={"home_identity": None}
            )
        else:
            answer = await admin.open("PATCH", path, json={"home_identity": None})
        assert (answer.status_code, answer.json()["home_identity"]) == (200, None)
        assert await other.who(a) is None
        assert failed(await karel.finish())
        assert await links(a) == {}
        await other.sign_in(a, "karel")
        await other.sign_in(k, "karel")
        assert (await other.link()).status_code == 200

    # It needs neither the home instance nor federation.
    await a.manage("set_mode", mode="off")
    await other.sign_in(a, "karel")
    answer = await other.open("PATCH", f"{a.origin}/api/auth/me", json={"home_identity": None})
    assert (answer.status_code, await links(a)) == (200, {})
    await a.manage("set_mode", mode="open")

    # A linking that was under way does not bring the identity back.
    await other.sign_in(a, "karel")
    started = (await other.start_link()).json()["authorization_url"]
    await other.come_back(await other.agree(started))
    kept = other.cookie(a, "__Host-cognis-home-login")
    second = new_browser()
    await second.sign_in(a, "karel")
    await second.sign_in(k, "karel")
    assert (await second.link()).status_code == 200
    await second.open("PATCH", f"{a.origin}/api/auth/me", json={"home_identity": None})
    await other.sign_in(a, "karel")
    late = await other.open(
        "POST", f"{a.origin}{LOGIN}/link/finish", cookies={"__Host-cognis-home-login": kept}
    )
    assert (late.status_code, late.json()["error"]["code"]) == (409, "home_login_expired")
    assert await links(a) == {}


@both_databases
async def test_an_end_after_the_proof_still_counts(
    homes: Homes, new_browser: Callable[[], Browser], monkeypatch: pytest.MonkeyPatch
) -> None:
    a, k = homes.a, homes.k
    karel = await linked_browser(homes, new_browser())
    await a.manage("trust", origin="https://c.example.org")
    prove = HomeLogins.prove

    async def ended_by(
        end: Callable[[], Awaitable[Any]], step: Callable[[], Awaitable[httpx.Response]]
    ) -> httpx.Response:
        async def proved(self: HomeLogins, returned: LoginReturn, *, client_ip: str) -> Any:
            person = await prove(self, returned, client_ip=client_ip)
            await end()
            return person

        with monkeypatch.context() as patched:
            patched.setattr(HomeLogins, "prove", proved)
            return await step()

    async def change(action: Any, *arguments: Any) -> None:
        async with a.app.state.session_factory() as session:
            await action(session, *arguments)
            await session.commit()

    ends = [
        (
            lambda: a.manage("block", origin=k.origin),
            lambda: a.manage("unblock", origin=k.origin),
        ),
        (
            lambda: a.manage("untrust", origin=k.origin),
            lambda: a.manage("trust", origin=k.origin),
        ),
        (lambda: a.manage("set_mode", mode="off"), lambda: a.manage("set_mode", mode="open")),
    ]
    for end, resume in ends:
        assert failed(await ended_by(end, karel.sign_in_with_home))
        await resume()
    disable = (lambda: change(disable_user, KAREL, ADMIN), lambda: change(enable_user, KAREL))
    assert failed(await ended_by(disable[0], karel.sign_in_with_home))
    await disable[1]()
    assert failed(await ended_by(lambda: change(unlink_home, KAREL), karel.sign_in_with_home))
    assert await karel.who(a) is None

    await karel.sign_in(a, "karel")
    for end, resume in ends:
        refused = await ended_by(end, karel.link)
        assert (refused.status_code, refused.json()["error"]["code"]) == (403, "home_not_trusted")
        await resume()
    # A new password, for example, while the home instance answers.
    refused = await ended_by(lambda: change(_sign_out_everywhere, KAREL), karel.link)
    assert (refused.status_code, refused.json()["error"]["code"]) == (409, "home_login_expired")
    assert await links(a) == {}


@both_databases
async def test_a_confirmed_end_is_a_boundary(
    homes: Homes, new_browser: Callable[[], Browser], monkeypatch: pytest.MonkeyPatch
) -> None:
    a, k = homes.a, homes.k
    karel = await linked_browser(homes, new_browser())
    await a.manage("trust", origin="https://c.example.org")

    async def ended_during(
        owner: Application, end: str, other: Application, step: Callable[[], Awaitable[Any]]
    ) -> Any:
        """Let an administrator of ``owner`` end it right after the last check of a step."""
        policy, read = owner.federation.policy, FederationPolicy.read_in
        ending: list[asyncio.Task[Any]] = []
        answered: list[bool] = []

        async def read_in(self: FederationPolicy, session: Any, *, hold: bool = False) -> Any:
            state = await read(self, session, hold=hold)
            if hold and self is policy and not ending:
                ending.append(asyncio.create_task(owner.manage(end, origin=other.origin)))
                done, _ = await asyncio.wait(ending, timeout=1)
                answered.append(bool(done))
            return state

        with monkeypatch.context() as patched:
            patched.setattr(FederationPolicy, "read_in", read_in)
            answer = await step()
        # Nobody is told that it ended while somebody can still come in.
        assert answered == [False]
        await ending[0]
        return answer

    # Who was first is in, and nobody after the administrator got the answer.
    answer = await ended_during(a, "block", k, karel.sign_in_with_home)
    assert answer.json()["user"]["email"] == KAREL
    await karel.post(a, "/api/auth/logout")
    assert failed(await karel.sign_in_with_home())
    await a.manage("unblock", origin=k.origin)

    # The same holds at home, when the person agrees and when the code is exchanged.
    started = await karel.start()
    address = await ended_during(k, "block", a, lambda: karel.agree(started))
    await karel.come_back(address)
    assert failed(await karel.finish())
    await k.manage("unblock", origin=a.origin)
    await karel.come_back(await karel.agree(await karel.start()))
    answer = await ended_during(k, "block", a, karel.finish)
    assert answer.json()["user"]["email"] == KAREL
    await k.manage("unblock", origin=a.origin)

    alice = new_browser()
    await alice.sign_in(a, "alice")
    await alice.sign_in(k, "mallory")
    answer = await ended_during(a, "block", k, lambda: alice.link("mallory"))
    assert answer.status_code == 200
    assert await links(a) == {KAREL: "karel", "alice@example.com": "mallory"}
    await alice.post(a, "/api/auth/logout")
    assert failed(await alice.sign_in_with_home())
    await a.manage("unblock", origin=k.origin)

    # A second factor that exists, and one that has to be set up first.
    codes = await enable_second_factor(karel)
    asked = await karel.sign_in_with_home()
    body = {"challenge_token": asked.json()["challenge_token"], "code": codes.pop()}
    answer = await ended_during(
        a, "untrust", k, lambda: karel.post(a, "/api/auth/mfa/verify", body)
    )
    assert answer.json()["user"]["email"] == KAREL
    await a.manage("trust", origin=k.origin)
    async with a.app.state.session_factory() as session:
        await session.merge(
            Setting(key="security.mfa_policy", category="security", value="required")
        )
        await session.commit()
    asked = await alice.sign_in_with_home()
    challenge = {"challenge_token": asked.json()["challenge_token"]}
    setup = await alice.post(a, "/api/auth/mfa/setup/start", challenge)
    body = {**challenge, "code": pyotp.TOTP(setup.json()["secret"]).now()}
    answer = await ended_during(
        a, "untrust", k, lambda: alice.post(a, "/api/auth/mfa/setup/confirm", body)
    )
    assert answer.json()["user"]["email"] == "alice@example.com"


@both_databases
async def test_the_home_instance_looks_again_before_it_answers(
    homes: Homes, new_browser: Callable[[], Browser], monkeypatch: pytest.MonkeyPatch
) -> None:
    a, k = homes.a, homes.k
    karel = await linked_browser(homes, new_browser())
    is_instance, admit_login = RemoteKeySource.is_instance, FederationGate.admit_login

    async def found(self: RemoteKeySource, origin: Any, *, client_ip: str) -> bool:
        answers = await is_instance(self, origin, client_ip=client_ip)
        await k.manage("block", origin=a.origin)
        return answers

    async def admitted(self: FederationGate, assertion: str, *, client_ip: str) -> Any:
        issuer = await admit_login(self, assertion, client_ip=client_ip)
        await k.manage("block", origin=a.origin)
        return issuer

    # It asks whether a Cognis answers there, which can take a while, and then gives a code.
    await karel.open("GET", await karel.start())
    shown = (await karel.get(k, f"{LOGIN}/request")).json()
    agreed = {name: shown[name] for name in ("request_id", "account", "handle")}
    with monkeypatch.context() as patched:
        patched.setattr(RemoteKeySource, "is_instance", found)
        refused = await karel.post(k, f"{LOGIN}/request", {**agreed, "approved": True})
    assert (refused.status_code, refused.json()["error"]["code"]) == (403, "instance_not_allowed")
    assert await count(k, FederationLoginCodeRow) == 0
    await k.manage("unblock", origin=a.origin)

    # It proves who asks, and then exchanges the code.
    await karel.come_back(await karel.agree(await karel.start()))
    with monkeypatch.context() as patched:
        patched.setattr(FederationGate, "admit_login", admitted)
        assert failed(await karel.finish())
    assert await karel.who(a) is None


@both_databases
async def test_both_ways_to_sign_in_can_finish_at_once(
    homes: Homes, new_browser: Callable[[], Browser], monkeypatch: pytest.MonkeyPatch
) -> None:
    a = homes.a
    karel, other = await linked_browser(homes, new_browser()), new_browser()
    await karel.sign_in(a, "karel")
    codes = await enable_second_factor(karel)
    with_home = await karel.sign_in_with_home()
    with_password = await other.post(a, "/api/auth/login", {"email": KAREL, "password": PASSWORD})
    auth = importlib.import_module("cognis.api.routes.auth")
    reserve = auth.reserve_user_mfa_attempt
    reserved = asyncio.Event()

    async def reserve_slowly(*arguments: Any, **options: Any) -> bool:
        answer: bool = await reserve(*arguments, **options)
        if not reserved.is_set():
            reserved.set()
            await asyncio.sleep(1)
        return answer

    def verify(browser: Browser, asked: httpx.Response) -> Awaitable[httpx.Response]:
        body = {"challenge_token": asked.json()["challenge_token"], "code": codes.pop()}
        return browser.post(a, "/api/auth/mfa/verify", body)

    # The password is first to lock the attempts of the account, and needs the account next.
    with monkeypatch.context() as patched:
        patched.setattr(auth, "reserve_user_mfa_attempt", reserve_slowly)
        first = asyncio.ensure_future(verify(other, with_password))
        await reserved.wait()
        second = await verify(karel, with_home)
    assert ((await first).status_code, second.status_code) == (200, 200)
    assert [await browser.who(a) for browser in (karel, other)] == [KAREL, KAREL]


async def _sign_out_everywhere(session: Any, email: str) -> None:
    await revoke_user_auth_sessions(session, user_email=email)


@both_databases
async def test_the_second_factor_does_not_outlive_the_trust(
    homes: Homes, new_browser: Callable[[], Browser]
) -> None:
    a, k = homes.a, homes.k
    karel = await linked_browser(homes, new_browser())
    await karel.sign_in(a, "karel")
    codes = await enable_second_factor(karel)
    await a.manage("trust", origin="https://c.example.org")

    async def verify(asked: httpx.Response) -> int:
        body = {"challenge_token": asked.json()["challenge_token"], "code": codes[-1]}
        return (await karel.post(a, "/api/auth/mfa/verify", body)).status_code

    async def unlink() -> None:
        async with a.app.state.session_factory() as session:
            assert await unlink_home(session, KAREL)
            await session.commit()

    for end, resume in (
        (("block", {"origin": k.origin}), ("unblock", {"origin": k.origin})),
        (("untrust", {"origin": k.origin}), ("trust", {"origin": k.origin})),
        (("set_mode", {"mode": "off"}), ("set_mode", {"mode": "open"})),
    ):
        asked = await karel.sign_in_with_home()
        await a.manage(end[0], **end[1])
        assert await verify(asked) == 401
        await a.manage(resume[0], **resume[1])
    # After a password, the instance has no say.
    signed_in = await karel.post(a, "/api/auth/login", {"email": KAREL, "password": PASSWORD})
    await a.manage("block", origin=k.origin)
    assert await verify(signed_in) == 200
    codes.pop()
    await a.manage("unblock", origin=k.origin)
    await karel.post(a, "/api/auth/logout")

    asked = await karel.sign_in_with_home()
    await unlink()
    assert await verify(asked) == 401
    assert await karel.who(a) is None
    assert await count(a, MfaChallenge) > 0


@both_databases
async def test_a_deleted_account_takes_its_link_with_it(
    homes: Homes, new_browser: Callable[[], Browser]
) -> None:
    a, k = homes.a, homes.k
    karel = await linked_browser(homes, new_browser())

    async def delete(home: Application) -> None:
        async with home.app.state.session_factory() as session:
            await disable_user(session, KAREL, ADMIN)
            await session.commit()
        async with home.app.state.session_factory() as session:
            await delete_user_data(session, KAREL, actor_email=ADMIN, artifact_store=None)
            await session.commit()

    await delete(a)
    assert await links(a) == {}
    assert failed(await karel.sign_in_with_home())
    # Another account with the same email is another account.
    await move_in(a, "karel")
    assert failed(await karel.sign_in_with_home())

    # At home, the codes that wait go too.
    await karel.agree(await karel.start())
    assert await count(k, FederationLoginCodeRow) > 0
    await delete(k)
    assert await count(k, FederationLoginCodeRow) == 0


# --- What strangers can do ---


@both_databases
async def test_strangers_learn_nothing_and_reach_nobody(
    homes: Homes, new_browser: Callable[[], Browser], monkeypatch: pytest.MonkeyPatch
) -> None:
    a, k = homes.a, homes.k
    stranger = new_browser()
    contacted: list[str] = []
    client = a.federation.runtime.client
    request = client.request
    only_a_failure = {'cognis_federation_home_logins_total{outcome="failed"}': 1}

    # Somebody signs in there who is not linked here. It is the first contact of the two, so
    # each of them fetches the keys of the other one, and nobody can see that in the metrics.
    await a.manage("trust", origin=k.origin)
    await stranger.sign_in(k, "mallory")
    fetched: list[str] = []

    async def fetching(origin: str, method: str, target: str, **options: Any) -> Any:
        fetched.append(target)
        return await request(origin, method, target, **options)

    monkeypatch.setattr(client, "request", fetching)
    before = await _public_counters(stranger, a)
    not_linked = await stranger.sign_in_with_home()
    assert _moved(before, await _public_counters(stranger, a)) == only_a_failure
    assert fetched == [TOKEN_PATH, DISCOVERY_PATH]
    # Nor does it save the next request between them the fetch that everybody can see.
    before = await _public_counters(stranger, a)
    assert await k.use(a, "unknown") == 404
    moved = _moved(before, await _public_counters(stranger, a))
    assert moved['cognis_federation_discovery_fetches_total{outcome="ok"}'] == 1
    await linked_browser(homes, new_browser())

    async def watched(origin: str, *arguments: Any, **options: Any) -> Any:
        contacted.append(origin)
        return await request(origin, *arguments, **options)

    monkeypatch.setattr(client, "request", watched)
    await a.manage("block", origin="https://c.example.org")

    async def attempt(home: str) -> tuple[Any, ...]:
        """Start with a typed instance and bring back an invented code."""
        started = await stranger.post(a, f"{LOGIN}/start", {"home": home})
        address = started.json()["authorization_url"]
        fields = parameters(address)
        invented = {
            "code": new_secret(),
            "state": fields["state"],
            "iss": address.split("/api/")[0],
        }
        landed = await stranger.come_back(f"{a.origin}{CALLBACK_PATH}?{urlencode(invented)}")
        answer = await stranger.finish()
        return (
            started.status_code,
            sorted(started.json()),
            landed,
            answer.status_code,
            answer.text,
        )

    async def counted(home: str) -> tuple[Any, ...]:
        """Attempt it, and tell what everybody can see of it in the metrics of both."""
        before = await _public_counters(stranger, a)
        answer = await attempt(home)
        return answer, _moved(before, await _public_counters(stranger, a))

    trusted, seen = await counted(k.origin.removeprefix("https://"))
    assert trusted[3] == FAILED
    assert contacted == [k.origin]
    assert seen == only_a_failure
    assert (not_linked.status_code, not_linked.text) == trusted[3:]
    contacted.clear()
    for home in ("c.example.org", "unknown.example.org", "@alice@unknown.example.org"):
        assert await counted(home) == (trusted, seen)
    assert contacted == []
    monkeypatch.setattr(client, "request", unreachable)
    assert await attempt(k.origin.removeprefix("https://")) == trusted
    monkeypatch.setattr(client, "request", request)
    # Each of them would have had its answer after the same time.
    assert len(homes.waited) == 6
    assert all(7 < seconds <= 8 for seconds in homes.waited)

    # What cannot be an address is refused at once, and so is this instance itself.
    for home in ("", "not a host", "https://k.example.org/path", "@@", a.origin):
        refused = await stranger.post(a, f"{LOGIN}/start", {"home": home})
        assert refused.status_code == 422, home

    # One client cannot use up what others need: they have a budget each.
    monkeypatch.setattr(client, "request", watched)
    contacted.clear()
    homes.limit_returns(RETURNS_PER_MINUTE)
    statuses = []
    for _ in range(RETURNS_PER_MINUTE + 3):
        address = await stranger.start()
        fields = {"code": new_secret(), "state": parameters(address)["state"], "iss": k.origin}
        await stranger.come_back(f"{a.origin}{CALLBACK_PATH}?{urlencode(fields)}")
        statuses.append((await stranger.finish()).status_code)
    assert statuses == [401] * RETURNS_PER_MINUTE + [429] * 3
    assert len(contacted) == RETURNS_PER_MINUTE
    monkeypatch.setattr("cognis.api.routes.home_login.trusted_client_ip", lambda _: "198.51.100.9")
    karel = new_browser()
    await karel.sign_in(k, "karel")
    assert (await karel.sign_in_with_home()).status_code == 200
    # Even where many of them used up the sign-ins that the home instance answers, it answers
    # what the people here ask for otherwise.
    limit = RETURNS_PER_MINUTE
    async with k.app.state.session_factory() as session:
        key = "federation.inbound_requests_per_minute"
        await session.merge(Setting(key=key, category="federation", value=limit))
        await session.commit()
    redeemer = Redeemer(homes, karel)
    before = await _public_counters(karel, a)
    # An address may send twice as many as an instance, so both limits refuse some of these.
    answers = [await redeemer.redeem(new_secret()) for _ in range(2 * limit + 1)]
    assert answers[-1].status_code == 429
    assert _moved(before, await _public_counters(karel, a)) == {}
    assert await a.use(k, "unknown") == 404


async def _public_counters(browser: Browser, home: Application) -> dict[str, float]:
    """What a sign-in could move. Both applications of a test count in the same place."""
    text = (await browser.get(home, "/api/metrics")).text
    names = (
        "home_logins",
        "inbound_requests",
        "outbound_requests",
        "discovery_fetches",
        "rate_limited",
    )
    prefixes = tuple(f"cognis_federation_{name}_total{{" for name in names)
    lines = [line.rsplit(" ", 1) for line in text.splitlines() if line.startswith(prefixes)]
    return {name: float(value) for name, value in lines}


def _moved(before: dict[str, float], after: dict[str, float]) -> dict[str, float]:
    changes = {name: value - before.get(name, 0) for name, value in after.items()}
    return {name: change for name, change in changes.items() if change}


async def unreachable(*_: Any, **__: Any) -> Any:
    raise FederationUnreachableError


@both_databases
async def test_nothing_answers_while_federation_is_off(
    homes: Homes, new_browser: Callable[[], Browser]
) -> None:
    a, k = homes.a, homes.k
    karel = await linked_browser(homes, new_browser())
    await karel.sign_in(a, "karel")
    address = await karel.start()
    calls = [
        ("POST", f"{a.origin}{LOGIN}/start", {"home": homes.handle("karel")}),
        ("POST", f"{a.origin}{LOGIN}/link", {"home": "x", "current_password": PASSWORD}),
        ("GET", f"{a.origin}{CALLBACK_PATH}?code=x&state=x&iss=x", None),
        ("POST", f"{a.origin}{LOGIN}/finish", {}),
        ("POST", f"{a.origin}{LOGIN}/link/finish", {}),
        ("GET", address, None),
        ("GET", f"{k.origin}{LOGIN}/request", None),
        (
            "POST",
            f"{k.origin}{LOGIN}/request",
            {"request_id": "x", "account": KAREL, "handle": None, "approved": True},
        ),
        ("POST", f"{k.origin}{TOKEN_PATH}", None),
        ("POST", f"{a.origin}{TOKEN_PATH}", None),
    ]
    for home in (a, k):
        await home.manage("set_mode", mode="off")
    assert (await karel.get(a, "/api/health")).json()["federation"] == {
        "active": False,
        "reason": "federation_disabled",
        "home_login_origin": None,
    }
    for method, target, body in calls:
        answer = await karel.open(method, target, json=body)
        assert (answer.status_code, target) == (404, target)
    for home in (a, k):
        await home.manage("set_mode", mode="open")
    # Without trust, only the side of the home instance answers.
    await a.manage("untrust", origin=k.origin)
    statuses = [(await karel.open(*call[:2], json=call[2])).status_code for call in calls]
    assert statuses[:5] == [404] * 5
    assert 404 not in (statuses[5], *statuses[8:])


# --- The home instance ---


@both_databases
async def test_the_home_instance_answers_only_what_the_person_saw(
    homes: Homes, new_browser: Callable[[], Browser]
) -> None:
    a, k = homes.a, homes.k
    await a.manage("trust", origin=k.origin)
    karel = new_browser()

    # The way to the consent leads through the sign-in there.
    address = await karel.start()
    assert (await karel.open("GET", address)).headers["location"] == "/home-login"
    assert (await karel.get(k, f"{LOGIN}/request")).status_code == 401
    await karel.sign_in(k, "karel")
    shown = (await karel.get(k, f"{LOGIN}/request")).json()
    assert shown == {
        "request_id": shown["request_id"],
        "instance": a.origin.removeprefix("https://"),
        "account": KAREL,
        "handle": homes.handle("karel"),
    }

    # Another window signed in with another account while the question was on the screen.
    agreed = {name: shown[name] for name in ("request_id", "account", "handle")}
    agreed["approved"] = True
    await karel.sign_in(k, "mallory")
    changed = await karel.post(k, f"{LOGIN}/request", agreed)
    assert (changed.status_code, changed.json()["error"]["code"]) == (409, "account_changed")
    # Or it changed the name that the other instance gets to know, which is not fixed yet.
    await karel.sign_in(k, "karel")
    profile = f"{k.origin}/api/auth/me"
    assert (await karel.open("PATCH", profile, json={"username": "karel.b"})).is_success
    changed = await karel.post(k, f"{LOGIN}/request", agreed)
    assert (changed.status_code, changed.json()["error"]["code"]) == (409, "account_changed")
    assert (await karel.open("PATCH", profile, json={"username": "karel"})).is_success
    # Or it had no username yet when the page opened, so the page could not show one.
    changed = await karel.post(k, f"{LOGIN}/request", {**agreed, "handle": None})
    assert (changed.status_code, changed.json()["error"]["code"]) == (409, "account_changed")
    assert await count(k, FederationLoginCodeRow) == 0

    # Another request replaced the one on the screen: agreeing does not reach it.
    await karel.open("GET", address)
    late = await karel.post(k, f"{LOGIN}/request", agreed)
    assert (late.status_code, late.json()["error"]["code"]) == (404, "no_sign_in_request")
    fields = parameters(address)
    other = {
        **fields,
        "client_id": "https://c.example.org",
        "redirect_uri": f"https://c.example.org{CALLBACK_PATH}",
    }
    await karel.open("GET", f"{k.origin}{AUTHORIZE_PATH}?{urlencode(other)}")
    late = await karel.post(k, f"{LOGIN}/request", agreed)
    assert not late.is_success
    assert await count(k, FederationLoginCodeRow) == 0
    # And nobody there is a Cognis, so there is nothing to agree to.
    refused = await karel.get(k, f"{LOGIN}/request")
    assert (refused.status_code, refused.json()["error"]["code"]) == (502, "federation_unreachable")

    # A request that is not exactly what an instance sends shows nothing at all.
    for change in (
        {"redirect_uri": f"https://c.example.org{CALLBACK_PATH}"},
        {"redirect_uri": f"{a.origin}{CALLBACK_PATH}/"},
        {"redirect_uri": f"{a.origin}/elsewhere"},
        {"response_type": "token"},
        {"response_type": "id_token"},
        {"scope": "openid profile"},
        {"code_challenge_method": "plain"},
        {"code_challenge": "short"},
        {"state": ""},
        {"client_id": k.origin, "redirect_uri": f"{k.origin}{CALLBACK_PATH}"},
    ):
        query = urlencode({**fields, **change})
        await karel.open("GET", f"{k.origin}{AUTHORIZE_PATH}?{query}")
        gone = await karel.get(k, f"{LOGIN}/request")
        assert (gone.status_code, gone.json()["error"]["code"]) == (404, "no_sign_in_request")
    repeated = f"{address}&{urlencode({'state': fields['state']})}"
    await karel.open("GET", repeated)
    assert (await karel.get(k, f"{LOGIN}/request")).status_code == 404

    # Another website cannot agree for the person.
    await karel.open("GET", address)
    question = (await karel.get(k, f"{LOGIN}/request")).json()
    agreed = {**agreed, "request_id": question["request_id"]}
    foreign = await karel.open(
        "POST", f"{k.origin}{LOGIN}/request", origin="https://c.example.org", json=agreed
    )
    assert foreign.status_code == 403

    # A field that this release does not know changes nothing, whatever it asks for.
    await karel.open("GET", f"{address}&prompt=none")
    question = (await karel.get(k, f"{LOGIN}/request")).json()
    assert question["instance"] == a.origin.removeprefix("https://")
    assert await count(k, FederationLoginCodeRow) == 0

    # Refusing leads back as well, and ends the attempt.
    back = await karel.agree(address, approved=False)
    assert parameters(back) == {
        "error": "access_denied",
        "state": fields["state"],
        "iss": k.origin,
    }
    assert await karel.come_back(back) == "/login?home=cancelled&returnTo=%2F"
    assert (await karel.finish()).status_code == 409
    assert await count(k, FederationLoginCodeRow) == 0

    # Who has no username yet gets it with the first answer, and the page cannot show it.
    async with k.app.state.session_factory() as session:
        await session.execute(update(User).values(username=None, username_locked_at=None))
        await session.commit()
    address = await karel.start()
    await karel.open("GET", address)
    shown = (await karel.get(k, f"{LOGIN}/request")).json()
    assert (shown["account"], shown["handle"]) == (KAREL, None)
    await karel.sign_in(k, "mallory")
    agreed = {name: shown[name] for name in ("request_id", "account", "handle")}
    changed = await karel.post(k, f"{LOGIN}/request", {**agreed, "approved": True})
    assert (changed.status_code, changed.json()["error"]["code"]) == (409, "account_changed")
    await karel.sign_in(k, "karel")
    assert parameters(await karel.agree(address))["code"]
    assert (await account(k, KAREL)).username is not None

    # An instance that is blocked at home gets no answer, not even that.
    await k.manage("block", origin=a.origin)
    await karel.open("GET", await karel.start())
    blocked = await karel.get(k, f"{LOGIN}/request")
    assert (blocked.status_code, blocked.json()["error"]["code"]) == (403, "instance_not_allowed")


class Redeemer:
    """Asks the home instance directly, as any instance or stranger could."""

    def __init__(self, homes: Homes, browser: Browser) -> None:
        self.homes = homes
        self.browser = browser
        self.verifier = new_secret()

    async def code(self) -> str:
        """Let karel agree to a sign-in whose verifier is known here."""
        a, k = self.homes.a, self.homes.k
        query = {
            "response_type": "code",
            "scope": "openid",
            "client_id": a.origin,
            "redirect_uri": f"{a.origin}{CALLBACK_PATH}",
            "state": new_secret(),
            "nonce": new_secret(),
            "code_challenge": code_challenge(self.verifier),
            "code_challenge_method": "S256",
        }
        address = await self.browser.agree(f"{k.origin}{AUTHORIZE_PATH}?{urlencode(query)}")
        return parameters(address)["code"]

    async def assertion(self, **changes: Any) -> str:
        a, k = self.homes.a, self.homes.k
        values = {"audience": k.origin, "claims": {"sub": a.origin}, **changes}
        token_type = values.pop("token_type", CLIENT_TOKEN_TYPE)
        signer = values.pop("signer", a.federation.runtime.signer)
        token: str = await signer.sign_token(token_type, **values)
        return token

    async def redeem(self, code: str, **changes: Any) -> httpx.Response:
        a, k = self.homes.a, self.homes.k
        fields = {
            "code": code,
            "verifier": self.verifier,
            "redirect_uri": f"{a.origin}{CALLBACK_PATH}",
            **changes,
        }
        if "assertion" not in fields:
            fields["assertion"] = await self.assertion()
        return await self.browser.open(
            "POST",
            f"{k.origin}{TOKEN_PATH}",
            content=CodeExchange(**fields).body(),
        )


@both_databases
async def test_a_code_works_once_for_whom_it_was_made(
    homes: Homes, new_browser: Callable[[], Browser]
) -> None:
    a, k = homes.a, homes.k
    karel = new_browser()
    await karel.sign_in(k, "karel")
    redeemer = Redeemer(homes, karel)

    code = await redeemer.code()
    async with k.app.state.session_factory() as session:
        [row] = await session.scalars(select(FederationLoginCodeRow))
    assert code not in json.dumps(
        {column.name: str(getattr(row, column.name)) for column in row.__table__.columns}
    )
    answer = await redeemer.redeem(code)
    assert (answer.status_code, list(answer.json())) == (200, ["id_token"])
    assert answer.headers["cache-control"] == "no-store"

    async def refused(code: str, **changes: Any) -> None:
        answer = await redeemer.redeem(code, **changes)
        assert (answer.status_code, answer.json()["error"]["code"]) == (400, "invalid_grant")
        # Whoever presents a code uses it up, also when it was not theirs.
        again = await redeemer.redeem(code)
        assert again.status_code == 400

    await refused(code)
    await refused(await redeemer.code(), verifier=new_secret())
    await refused(await redeemer.code(), redirect_uri=f"{a.origin}/elsewhere")
    # Two at once: one of them gets it.
    code = await redeemer.code()
    both = await asyncio.gather(redeemer.redeem(code), redeemer.redeem(code))
    assert sorted(answer.status_code for answer in both) == [200, 400]

    async def change(statement: Any) -> None:
        async with k.app.state.session_factory() as session:
            await session.execute(statement)
            await session.commit()

    late = await redeemer.code()
    past = datetime.now(UTC) - timedelta(seconds=1)
    await change(update(FederationLoginCodeRow).values(expires_at=past))
    await refused(late)
    # Made for another instance.
    other = await redeemer.code()
    await change(update(FederationLoginCodeRow).values(client_origin="https://c.example.org"))
    await refused(other)
    # The person signed out everywhere, or was disabled, before the instance asked.
    ended = await redeemer.code()
    await change(update(User).values(auth_version=User.auth_version + 1))
    await refused(ended)
    await karel.sign_in(k, "karel")
    ended = await redeemer.code()
    await change(update(User).where(User.email == KAREL).values(is_active=False))
    await refused(ended)
    await change(update(User).values(is_active=True))

    # Nothing remembers for long who agreed to what, also when nobody came for the code.
    await redeemer.code()
    await change(update(FederationLoginCodeRow).values(expires_at=past))
    code = await redeemer.code()
    await k.app.state.login_provider.clean_up()
    assert await count(k, FederationLoginCodeRow) == 1

    # Only a proof of the instance itself counts, and every other one gets the same answer.
    request_token = a.federation.runtime.signer.sign(
        audience=k.origin, subject="instance", method="POST", target=TOKEN_PATH, body=b""
    )
    proofs = [
        request_token,
        await redeemer.assertion(token_type=ID_TOKEN_TYPE),
        await redeemer.assertion(claims={"sub": "https://c.example.org"}),
        await redeemer.assertion(claims={}),
        await redeemer.assertion(audience="https://c.example.org"),
        await redeemer.assertion(audience=a.origin, signer=k.federation.runtime.signer),
        "",
        "not.a.token",
    ]
    answers = [await redeemer.redeem(code, assertion=proof) for proof in proofs]
    assert {answer.status_code for answer in answers} == {401}
    assert len({answer.content for answer in answers}) == 1
    for content in (b"", b"x" * 9000, b"code=1&code=2", b"\xff"):
        answer = await karel.open("POST", f"{k.origin}{TOKEN_PATH}", content=content)
        assert answer.status_code == 401
    # None of them used up the code. After a block, the right proof is worth no more.
    await k.manage("block", origin=a.origin)
    assert (await redeemer.redeem(code)).status_code == 401
    await k.manage("unblock", origin=a.origin)
    assert (await redeemer.redeem(code)).status_code == 200
    # Neither token opens the routes for signed requests, also with all the claims of one.
    target = "/federation/v1/profiles/karel"
    claims = {
        "sub": "instance",
        "htm": "GET",
        "htu": target,
        "bsh": encode_base64url(hashlib.sha256(b"").digest()),
    }
    signer = a.federation.runtime.signer
    tokens = {
        kind: await redeemer.assertion(token_type=kind, claims=claims)
        for kind in (CLIENT_TOKEN_TYPE, ID_TOKEN_TYPE)
    }
    tokens["request"] = signer.sign(
        audience=k.origin, subject="instance", method="GET", target=target, body=b""
    )
    async with httpx.AsyncClient(verify=False) as client:
        for kind, token in tokens.items():
            answer = await client.get(
                f"https://127.0.0.1:{k.port}{target}", headers={"Authorization": f"Bearer {token}"}
            )
            assert (answer.status_code == 401) == (kind != "request"), kind


@both_databases
async def test_a_home_instance_vouches_only_for_its_own_people_and_this_sign_in(
    homes: Homes, new_browser: Callable[[], Browser], monkeypatch: pytest.MonkeyPatch
) -> None:
    a, k = homes.a, homes.k
    karel = await linked_browser(homes, new_browser())
    signer = k.federation.runtime.signer
    client = a.federation.runtime.client
    # Somebody else's account here is linked to a karel on another instance.
    async with a.app.state.session_factory() as session:
        now = datetime.now(UTC)
        session.add(FederationInstanceRow(instance_id="fin_c", origin="https://c.example.org"))
        await session.flush()
        session.add(
            FederationHomeLinkRow(
                user_email="alice@example.com", instance_id="fin_c", username="karel", linked_at=now
            )
        )
        await session.commit()
    await a.manage("trust", origin="https://c.example.org")
    c = Sender(canonicalize_origin("https://c.example.org"))

    async def sign_in(answer: Callable[[str], Awaitable[Any]]) -> httpx.Response:
        """Let the home instance answer the exchange with something else.

        Whoever needs the keys of the other instance can fetch them.
        """
        address = await karel.start()
        nonce = parameters(address)["nonce"]
        back = await karel.agree(address)
        await karel.come_back(back)

        async def request(origin: str, method: str, target: str, **_: Any) -> FederationResponse:
            if target == DISCOVERY_PATH:
                assert origin == c.record.document.origin
                return FederationResponse(
                    200, httpx.Headers(), c.record.document.model_dump_json().encode()
                )
            body = await answer(nonce)
            content = body if isinstance(body, bytes) else json.dumps(body).encode()
            return FederationResponse(200, httpx.Headers(), content)

        with monkeypatch.context() as patched:
            patched.setattr(client, "request", request)
            return await karel.finish()

    def token(token_type: str = ID_TOKEN_TYPE, audience: str = a.origin, **claims: str) -> Any:
        async def answer(nonce: str) -> Any:
            content = {"sub": homes.handle("karel"), "nonce": nonce, **claims}
            return {
                "id_token": await signer.sign_token(token_type, audience=audience, claims=content)
            }

        return answer

    async def of_a(nonce: str) -> Any:
        claims = {"sub": homes.handle("karel"), "nonce": nonce}
        own = await a.federation.runtime.signer.sign_token(
            ID_TOKEN_TYPE, audience=k.origin, claims=claims
        )
        return {"id_token": own}

    async def of_c(nonce: str) -> Any:
        """A perfect token of another trusted instance, which nobody asked."""
        claims = {"sub": "@karel@c.example.org", "nonce": nonce}
        other = RequestSigner(c.local)
        token = await other.sign_token(ID_TOKEN_TYPE, audience=a.origin, claims=claims)
        return {"id_token": token}

    def nothing(body: Any) -> Any:
        async def answer(nonce: str) -> Any:
            return body

        return answer

    assert (await sign_in(token())).json()["user"]["email"] == KAREL
    await karel.post(a, "/api/auth/logout")
    for wrong in (
        token(nonce=new_secret()),
        token(sub="@karel@c.example.org"),
        token(sub="karel"),
        token(sub=""),
        token(audience="https://c.example.org"),
        token(token_type=CLIENT_TOKEN_TYPE),
        of_a,
        of_c,
        nothing({}),
        nothing({"id_token": None}),
        nothing({"id_token": "not.a.token"}),
        nothing(b"not json"),
    ):
        assert failed(await sign_in(wrong))
        assert await karel.who(a) is None
