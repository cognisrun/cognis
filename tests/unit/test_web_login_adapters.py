"""Reddit login adapter against a local Reddit-like site in real Chromium."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import AsyncIterator, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import pytest
import pytest_asyncio
from playwright.async_api import async_playwright

from cognis.tools.executor.web.backends.reddit import reddit_thread_document
from cognis.tools.executor.web.login_adapters import (
    LoginOutcomeCode,
    RedditLoginAdapter,
    adapter_for,
)

USERNAME = "alice@example.com"
PASSWORD = "correct-horse-synthetic"
OTP = "246810"
SESSION = "session-token-synthetic"

# Like Reddit's faceplate-text-input: the real <input> lives in an open shadow root.
_LOGIN_PAGE = b"""<!doctype html><title>Log In</title>
<script>
customElements.define("fake-text-input", class extends HTMLElement {
  connectedCallback() {
    const root = this.attachShadow({mode: "open"});
    const input = document.createElement("input");
    for (const name of ["name", "type", "autocomplete"]) {
      if (this.hasAttribute(name)) input.setAttribute(name, this.getAttribute(name));
    }
    root.append(input);
  }
  get value() { return this.shadowRoot.querySelector("input").value; }
});
// Like Reddit's login form: each step POSTs its fields, and the answer's status
// decides (200 signed in, 202 code required, 400 rejected, 401 reCAPTCHA refused).
async function submit(path, fields) {
  const response = await fetch(path, {method: "POST", body: new URLSearchParams(fields)});
  if (response.status === 200) { location.href = "/"; return; }
  if (response.status === 202) {
    document.querySelector("#credentials").hidden = true;
    document.querySelector("#otp").hidden = false;
    return;
  }
  document.querySelector("#error").textContent = await response.text();
}
document.addEventListener("keydown", (event) => {
  if (event.key !== "Enter") return;
  const value = (id) => document.querySelector(id).value;
  if (!document.querySelector("#otp").hidden) {
    submit("/svc/shreddit/account/login/otp", {otp: value("#one-time-code")});
    return;
  }
  submit("/svc/shreddit/account/login", {
    username: value("#login-username"), password: value("#login-password"),
  });
});
</script>
<div id="credentials">
  <fake-text-input id="login-username" name="username"></fake-text-input>
  <fake-text-input id="login-password" name="password" type="password"></fake-text-input>
</div>
<div id="otp" hidden>
  <fake-text-input id="one-time-code" name="appOtp" autocomplete="one-time-code">
  </fake-text-input>
</div>
<p id="error"></p>"""

# Move the page to another site (``__HOP__``) on the first printable key, or as
# soon as the password field gets focus, i.e. right before its value is written.
_HOP_SCRIPTS = {
    "key": b"""<script>
document.addEventListener("keydown", (event) => {
  if (event.key.length === 1 && !event.ctrlKey && !event.metaKey) location.href = "__HOP__";
});
</script>""",
    "password_focus": b"""<script>
document.addEventListener("focusin", (event) => {
  if (event.target.id === "login-password") location.href = "__HOP__";
});
</script>""",
}

# A copycat login page whose field ``__FIELD__`` takes focus on its own.
_AUTOFOCUS_SCRIPT = b"""<script>
addEventListener("load", () => {
  document.querySelector("#__FIELD__").shadowRoot.querySelector("input").focus();
});
</script>"""

_CAPTCHA_PAGE = b"""<!doctype html><title>Prove your humanity</title>
<iframe src="/recaptcha/api2/anchor" width="300" height="80"></iframe>"""

_THREAD = [
    {
        "data": {
            "children": [
                {
                    "data": {
                        "title": "Synthetic thread title",
                        "author": "bob_example",
                        "subreddit_name_prefixed": "r/example",
                        "selftext": "Body of the synthetic post.",
                        "created_utc": 1700000000,
                        "permalink": "/r/example/comments/abc1/hello/",
                    }
                }
            ]
        }
    },
    {
        "data": {
            "children": [
                {"kind": "t1", "data": {"author": "carol_example", "body": "First reply."}},
                {"kind": "t1", "data": {"author": "dave_example", "body": "Second reply."}},
            ]
        }
    },
]


_THREAD_PAGE = (
    "<!doctype html><title>Synthetic thread page</title><main><article>"
    "<h1>Synthetic thread page</h1>"
    '<img src="/chart.png" alt="Synthetic chart" width="640" height="480">'
    + "".join(
        f"<p>Rendered reply {index} explains the synthetic topic in a few plain sentences, "
        "so the page has enough text to count as an article.</p>"
        for index in range(12)
    )
    + "</article></main>"
).encode()


class _Site:
    def __init__(
        self,
        *,
        otp_required: bool = False,
        captcha: bool = False,
        hop_to: str | None = None,
        hop_on: str = "key",
        autofocus: str | None = None,
        home_redirect: str | None = None,
        everyone_logged_in: bool = False,
        signed_in_thread_page: tuple[int, bytes] | None = None,
        pages: dict[str, tuple[int, bytes]] | None = None,
        refuse_recaptcha: bool = False,
        recaptcha_frame: bool = False,
        answer_delay_seconds: float = 0.0,
        sandbox_login: bool = False,
    ) -> None:
        # Serve the login page as content that must not act for the site.
        self.sandbox_login = sandbox_login
        # Answer every login like Reddit does when it refuses the page's reCAPTCHA token.
        self.refuse_recaptcha = refuse_recaptcha
        # Show a visible reCAPTCHA frame next to the login form.
        self.recaptcha_frame = recaptcha_frame
        self.answer_delay_seconds = answer_delay_seconds
        self.home_redirect = home_redirect
        # Status and HTML of the thread page for a signed-in reader.
        self.signed_in_thread_page = signed_in_thread_page
        # Further HTML pages by path: status and body.
        self.pages = pages or {}
        self.everyone_logged_in = everyone_logged_in
        self.otp_required = otp_required
        self.captcha = captcha
        self.hop_to = hop_to
        self.hop_on = hop_on
        self.autofocus = autofocus
        self.login_bodies: list[dict[str, Any]] = []
        self.thread_queries: list[str] = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        site = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: object) -> None:
                return

            def _logged_in(self) -> bool:
                cookie = self.headers.get("Cookie") or ""
                return site.everyone_logged_in or f"reddit_session={SESSION}" in cookie

            def do_GET(self) -> None:
                path = urlsplit(self.path).path
                if path == "/login/":
                    page = _CAPTCHA_PAGE if site.captcha else _LOGIN_PAGE
                    if site.hop_to:
                        hop = _HOP_SCRIPTS[site.hop_on]
                        page += hop.replace(b"__HOP__", site.hop_to.encode())
                    if site.autofocus:
                        page += _AUTOFOCUS_SCRIPT.replace(b"__FIELD__", site.autofocus.encode())
                    if site.recaptcha_frame:
                        page += b'<iframe src="/recaptcha/api2/anchor" width="300" height="80"></iframe>'
                    sandbox = {"Content-Security-Policy": "sandbox allow-scripts allow-forms"}
                    self._send(200, "text/html", page, sandbox if site.sandbox_login else None)
                elif path == "/api/me.json":
                    body = {"data": {"name": "alice_example"}} if self._logged_in() else {}
                    self._json(200, body)
                elif path == "/r/example/comments/abc1/hello/.json":
                    site.thread_queries.append(urlsplit(self.path).query)
                    if self._logged_in():
                        self._json(200, _THREAD)
                    else:
                        self._json(403, {"message": "Forbidden"})
                elif path == "/r/example/comments/abc1/hello/":
                    status, page = (
                        site.signed_in_thread_page
                        if site.signed_in_thread_page and self._logged_in()
                        else (200, _THREAD_PAGE)
                    )
                    self._send(status, "text/html", page)
                elif path in site.pages:
                    self._send(site.pages[path][0], "text/html", site.pages[path][1])
                elif path == "/" and site.home_redirect:
                    self._send(302, "text/plain", b"", {"Location": site.home_redirect})
                elif path == "/":
                    self._send(200, "text/html", b"<!doctype html><title>Home</title>home")
                else:
                    self._send(404, "text/plain", b"missing")

            def do_POST(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = dict(parse_qsl(self.rfile.read(length).decode()))
                site.login_bodies.append(body)
                time.sleep(site.answer_delay_seconds)
                # Like Reddit's, a persistent cookie: a browser profile keeps it.
                signed_in = {
                    "Set-Cookie": f"reddit_session={SESSION}; Path=/; HttpOnly; Max-Age=86400"
                }
                path = urlsplit(self.path).path
                if path == "/svc/shreddit/account/login/otp":
                    pending = "otp_pending=1" in (self.headers.get("Cookie") or "")
                    if pending and body.get("otp") == OTP:
                        self._send(200, "text/html", b"", signed_in)
                    else:
                        self._send(400, "text/html", b"Invalid code.")
                elif path != "/svc/shreddit/account/login":
                    self._send(404, "text/plain", b"missing")
                elif site.refuse_recaptcha:
                    self._send(
                        401,
                        "text/html",
                        b"Something went wrong logging in. Please try again.",
                    )
                elif body.get("username") != USERNAME or body.get("password") != PASSWORD:
                    # Reddit names the identifier the way it was entered.
                    entered = "email" if "@" in body.get("username", "") else "username"
                    self._send(400, "text/html", f"Invalid {entered} or password.".encode())
                elif site.otp_required:
                    self._send(202, "text/html", b"", {"Set-Cookie": "otp_pending=1; Path=/"})
                else:
                    self._send(200, "text/html", b"", signed_in)

            def _json(
                self, status: int, body: object, headers: dict[str, str] | None = None
            ) -> None:
                self._send(status, "application/json", json.dumps(body).encode(), headers)

            def _send(
                self,
                status: int,
                content_type: str,
                body: bytes,
                headers: dict[str, str] | None = None,
            ) -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                for key, value in (headers or {}).items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(body)

        return Handler


@pytest.fixture
def serve() -> Iterator[Any]:
    sites: list[_Site] = []

    def start(**kwargs: Any) -> _Site:
        site = _Site(**kwargs)
        threading.Thread(target=site.server.serve_forever, daemon=True).start()
        sites.append(site)
        return site

    yield start
    for site in sites:
        site.server.shutdown()
        site.server.server_close()


@pytest_asyncio.fixture
async def browser() -> AsyncIterator[Any]:
    async with async_playwright() as playwright:
        if not Path(playwright.chromium.executable_path).is_file():
            pytest.skip("Playwright Chromium is not installed")
        launched = await playwright.chromium.launch(headless=True)
        try:
            yield launched
        finally:
            await launched.close()


def _adapter(site: _Site) -> RedditLoginAdapter:
    return RedditLoginAdapter(base_url=site.base, settle_timeout_seconds=5)


async def _login(adapter: RedditLoginAdapter, page: Any, site: _Site, **overrides: Any) -> Any:
    arguments: dict[str, Any] = {
        "username": USERNAME,
        "password": PASSWORD,
        "totp": None,
        "binding": {"origin": site.base},
        "intensity": "off",
    }
    arguments.update(overrides)
    return await adapter.login(page, **arguments)


@pytest.mark.asyncio
async def test_login_then_thread_through_the_logged_in_json_api(browser: Any, serve: Any) -> None:
    site = serve()
    adapter = _adapter(site)
    context = await browser.new_context()
    page = await context.new_page()

    assert not await adapter.is_logged_in(page)
    outcome = await _login(adapter, page, site)

    assert outcome.code is LoginOutcomeCode.OK
    assert site.login_bodies == [{"username": USERNAME, "password": PASSWORD}]
    assert await adapter.is_logged_in(page)

    document = await adapter.fetch(page, "https://www.reddit.com/r/example/comments/abc1/hello/")
    assert document is not None
    assert document.title == "Synthetic thread title"
    assert "- u/carol_example: First reply." in document.content
    assert site.thread_queries == ["raw_json=1&limit=200"]

    # A new page of the same browser profile reuses the session without a login.
    reused = await context.new_page()
    assert await adapter.is_logged_in(reused)
    assert len(site.login_bodies) == 1
    await context.close()


@pytest.mark.asyncio
async def test_a_redirect_off_the_site_never_answers_for_its_session(
    browser: Any, serve: Any
) -> None:
    elsewhere = serve(everyone_logged_in=True)
    site = serve(home_redirect=f"{elsewhere.base}/")
    adapter = _adapter(site)
    page = await (await browser.new_context()).new_page()

    assert not await adapter.is_logged_in(page)
    assert page.url.startswith(elsewhere.base)
    assert (
        await adapter.fetch(page, "https://www.reddit.com/r/example/comments/abc1/hello/") is None
    )
    assert elsewhere.thread_queries == []


@pytest.mark.asyncio
@pytest.mark.parametrize("username", [USERNAME, "alice_example"], ids=["email", "username"])
async def test_bad_credentials(browser: Any, serve: Any, username: str) -> None:
    site = serve()
    adapter = _adapter(site)
    page = await (await browser.new_context()).new_page()

    outcome = await _login(adapter, page, site, username=username, password="wrong-synthetic")

    assert outcome.code is LoginOutcomeCode.BAD_CREDENTIALS
    # A distrusted browser gets the same answer, so the password is not blamed alone.
    assert "distrusts this browser" in outcome.detail
    assert not await adapter.is_logged_in(page)


@pytest.mark.asyncio
async def test_a_slow_rejection_is_not_mistaken_for_the_page_around_the_form(
    browser: Any, serve: Any
) -> None:
    # A reCAPTCHA frame shows while Reddit is still deciding the submitted login.
    site = serve(recaptcha_frame=True, answer_delay_seconds=1.5)
    page = await (await browser.new_context()).new_page()

    outcome = await _login(_adapter(site), page, site, password="wrong-synthetic")

    assert outcome.code is LoginOutcomeCode.BAD_CREDENTIALS


@pytest.mark.asyncio
async def test_a_refused_recaptcha_check_is_a_captcha_outcome(browser: Any, serve: Any) -> None:
    site = serve(refuse_recaptcha=True)
    page = await (await browser.new_context()).new_page()

    outcome = await _login(_adapter(site), page, site)

    assert outcome.code is LoginOutcomeCode.CAPTCHA
    assert site.login_bodies == [{"username": USERNAME, "password": PASSWORD}]


@pytest.mark.asyncio
async def test_one_time_code_step(browser: Any, serve: Any) -> None:
    site = serve(otp_required=True)
    adapter = _adapter(site)

    without = await _login(adapter, await (await browser.new_context()).new_page(), site)
    assert without.code is LoginOutcomeCode.TOTP_REQUIRED

    page = await (await browser.new_context()).new_page()
    outcome = await _login(adapter, page, site, totp=OTP)
    assert outcome.code is LoginOutcomeCode.OK
    assert site.login_bodies[-2:] == [{"username": USERNAME, "password": PASSWORD}, {"otp": OTP}]
    assert await adapter.is_logged_in(page)


@pytest.mark.asyncio
async def test_one_time_code_is_not_typed_where_its_own_binding_does_not_admit_the_page(
    browser: Any, serve: Any
) -> None:
    site = serve(otp_required=True)
    other = serve()
    page = await (await browser.new_context()).new_page()

    outcome = await _login(
        _adapter(site), page, site, totp=OTP, totp_binding={"origin": other.base}
    )

    assert outcome.code is LoginOutcomeCode.UNEXPECTED_PAGE
    assert site.login_bodies == [{"username": USERNAME, "password": PASSWORD}]
    assert await page.locator('input[autocomplete="one-time-code"]').first.input_value() == ""


@pytest.mark.asyncio
async def test_captcha_login_page(browser: Any, serve: Any) -> None:
    site = serve(captcha=True)
    page = await (await browser.new_context()).new_page()

    outcome = await _login(_adapter(site), page, site)

    assert outcome.code is LoginOutcomeCode.CAPTCHA
    assert site.login_bodies == []


@pytest.mark.asyncio
async def test_nothing_is_typed_into_a_page_outside_the_binding(browser: Any, serve: Any) -> None:
    site = serve()
    other = serve()
    page = await (await browser.new_context()).new_page()

    outcome = await _login(_adapter(site), page, site, binding={"origin": other.base})

    assert outcome.code is LoginOutcomeCode.UNEXPECTED_PAGE
    assert site.login_bodies == []
    username = page.locator('input[name="username"]').first
    assert await username.input_value() == ""


@pytest.mark.asyncio
async def test_a_sandboxed_page_at_the_address_of_the_site_gets_no_password(
    browser: Any, serve: Any
) -> None:
    site = serve(sandbox_login=True)
    page = await (await browser.new_context()).new_page()

    outcome = await _login(_adapter(site), page, site)

    assert outcome.code is LoginOutcomeCode.UNEXPECTED_PAGE
    assert page.url == f"{site.base}/login/"
    assert await page.locator('input[name="password"]').first.input_value() == ""
    assert site.login_bodies == []


@pytest.mark.asyncio
async def test_no_password_character_reaches_a_page_that_replaces_the_login_page(
    browser: Any, serve: Any
) -> None:
    copycat = serve(autofocus="login-password")
    site = serve(hop_to=f"{copycat.base}/login/", hop_on="password_focus")
    page = await (await browser.new_context()).new_page()

    outcome = await _login(_adapter(site), page, site, intensity="low")

    assert outcome.code is LoginOutcomeCode.UNEXPECTED_PAGE
    assert page.url.startswith(copycat.base)
    copycat_password = page.locator('input[name="password"]').first
    await copycat_password.wait_for()
    assert await copycat_password.input_value() == ""
    assert all(PASSWORD not in json.dumps(body) for body in copycat.login_bodies)


@pytest.mark.asyncio
async def test_username_typing_stops_when_the_page_moves_to_another_site_mid_fill(
    browser: Any, serve: Any
) -> None:
    copycat = serve(autofocus="login-username")
    site = serve(hop_to=f"{copycat.base}/login/")
    page = await (await browser.new_context()).new_page()

    outcome = await _login(_adapter(site), page, site, intensity="low")

    assert copycat.login_bodies == []
    assert site.login_bodies == []
    assert outcome.code is LoginOutcomeCode.UNEXPECTED_PAGE
    assert page.url.startswith(copycat.base)
    assert await page.locator('input[name="username"]').first.input_value() == ""


@pytest.mark.asyncio
async def test_thread_fetch_without_a_session_falls_back_to_normal_extraction(
    browser: Any, serve: Any
) -> None:
    site = serve()
    page = await (await browser.new_context()).new_page()
    adapter = _adapter(site)

    assert (
        await adapter.fetch(page, "https://www.reddit.com/r/example/comments/abc1/hello/") is None
    )
    assert await adapter.fetch(page, "https://www.reddit.com/r/example/") is None


def test_adapter_registry_matches_reddit_hosts_only() -> None:
    assert isinstance(adapter_for("https://old.reddit.com/r/x/"), RedditLoginAdapter)
    assert isinstance(adapter_for("https://reddit.com/"), RedditLoginAdapter)
    assert adapter_for("https://reddit.com.evil.example/") is None
    assert adapter_for("https://notreddit.com/") is None


def test_thread_formatter_on_synthetic_json() -> None:
    document = reddit_thread_document(
        _THREAD,
        requested_url="https://www.reddit.com/r/example/comments/abc1/hello/",
        json_url="https://www.reddit.com/r/example/comments/abc1/hello/.json",
        output_format="markdown",
    )

    assert document is not None
    assert document.content.startswith("# Synthetic thread title\n\nr/example | u/bob_example | ")
    assert "Body of the synthetic post." in document.content
    assert "- u/dave_example: Second reply." in document.content
    assert (
        reddit_thread_document(
            [], requested_url="https://www.reddit.com/", json_url="x", output_format="markdown"
        )
        is None
    )
