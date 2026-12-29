"""web_fetch calls that run in their own browser session: logins, auth states, Reddit threads.

The browser parts drive ``handle_web_fetch`` against local sites in real
Chromium through the executor BrowserManager.
"""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import AsyncIterator, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import pytest_asyncio
from playwright.async_api import async_playwright

from cognis.models.captcha import CAPTCHA_SOLVE_RPC_KEY
from cognis.models.tool import ToolResult
from cognis.tools.executor.browser import captcha as captcha_module
from cognis.tools.executor.browser.captcha import CaptchaSolveOutcome
from cognis.tools.executor.browser.manager import (
    _OPEN_TEARDOWN_SECONDS,
    BROWSER_MANAGER_KEY,
    BrowserManager,
)
from cognis.tools.executor.web import handlers, login_adapters, session_fetch
from cognis.tools.executor.web.backends import browser as browser_backend
from cognis.tools.executor.web.backends import fetch_backend_for
from cognis.tools.executor.web.backends.browser import BrowserFetchBackend
from cognis.tools.executor.web.backends.reddit import RedditCommentUrl
from cognis.tools.executor.web.concurrency import (
    WEB_CONCURRENCY_KEY,
    WebConcurrencyController,
    WebConcurrencySettings,
)
from cognis.tools.executor.web.definitions import MAX_WEB_TIMEOUT_SECONDS, web_tool_definitions
from cognis.tools.executor.web.login_adapters import RedditLoginAdapter
from tests.unit.test_web_login_adapters import _CAPTCHA_PAGE, PASSWORD, USERNAME, _Site, serve

__all__ = ["serve"]

_THREAD_PATH = "/r/example/comments/abc1/hello/"


class _Context:
    def __init__(self, runtime_metadata: dict[str, Any], manager: BrowserManager | None) -> None:
        self.runtime_metadata = {
            "web_fetch_backends": ["direct", "browser"],
            "web_browser_human_timing": "off",
            "runtime_access": {"user_email": "alice@example.com"},
            **runtime_metadata,
        }
        self.shared_runtime_metadata = {BROWSER_MANAGER_KEY: manager} if manager else {}
        self.execution_scope_id = "scope-1"


class _NoDirect:
    """A direct backend that must not be used."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def fetch(self, url: str, **_kwargs: Any) -> ToolResult:
        self.calls.append(url)
        return ToolResult(output="direct", metadata={})


def _login(site: _Site, *, password: str = PASSWORD) -> dict[str, Any]:
    return {
        "username": USERNAME,
        "password": password,
        "binding": {"origin": site.base},
    }


@pytest_asyncio.fixture
async def manager(tmp_path: Path) -> AsyncIterator[BrowserManager]:
    async with async_playwright() as playwright:
        if not Path(playwright.chromium.executable_path).is_file():
            pytest.skip("Playwright Chromium is not installed")
    browser_manager = BrowserManager(
        runtime="playwright",
        channel=None,
        profile_base_dir=str(tmp_path / "profiles"),
        stealth_enabled=False,
        auto_consent="off",
        network_idle_after_dom_seconds=1,
    )
    try:
        yield browser_manager
    finally:
        await browser_manager.cleanup()


@pytest.fixture
def direct() -> Iterator[_NoDirect]:
    fake = _NoDirect()

    def resolve(metadata: dict[str, Any], name: str) -> Any:
        return fake if name == "direct" else fetch_backend_for(metadata, name)

    with patch.object(handlers, "fetch_backend_for", side_effect=resolve):
        yield fake


@pytest.fixture
def local_reddit(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Treat a local site as Reddit: its thread URL, adapter and plain HTTP."""

    sites: dict[str, RedditLoginAdapter] = {}

    def use(site: _Site) -> str:
        sites[site.base] = RedditLoginAdapter(base_url=site.base, settle_timeout_seconds=5)
        return f"{site.base}{_THREAD_PATH}"

    def adapter_for(url: str) -> RedditLoginAdapter | None:
        return next((a for base, a in sites.items() if url.startswith(base)), None)

    def thread(url: str) -> RedditCommentUrl | None:
        if any(url.startswith(base) for base in sites) and _THREAD_PATH in url:
            return RedditCommentUrl(subreddit="example", post_id="abc1", slug="hello")
        return None

    monkeypatch.setattr(session_fetch, "adapter_for", adapter_for)
    monkeypatch.setattr(session_fetch, "parse_reddit_comment_url", thread)
    monkeypatch.setattr(login_adapters, "parse_reddit_comment_url", thread)
    # web_fetch upgrades every URL to HTTPS; the local sites speak HTTP.
    monkeypatch.setattr(session_fetch, "sanitise_url", lambda url: url)
    monkeypatch.setattr(browser_backend, "sanitise_url", lambda url: url)
    return use


@pytest.mark.asyncio
async def test_login_once_then_reuse_the_profile_of_that_credential(
    manager: BrowserManager, serve: Any, local_reddit: Any, direct: _NoDirect
) -> None:
    site = serve()
    url = local_reddit(site)
    context = _Context({}, manager)

    first = await handlers.handle_web_fetch(
        {"url": url, "credential_ref": "$credential:reddit", "login": _login(site)}, context
    )
    second = await handlers.handle_web_fetch(
        {"url": url, "credential_ref": "$credential:reddit", "login": _login(site)}, context
    )
    other_credential = await handlers.handle_web_fetch(
        {"url": url, "credential_ref": "$credential:reddit-2", "login": _login(site)}, context
    )
    # The same credential replaced with another account's values: no reuse of
    # the profile still signed in as the first account.
    replaced_login = {**_login(site), "username": "erin@example.com"}
    replaced = await handlers.handle_web_fetch(
        {"url": url, "credential_ref": "$credential:reddit", "login": replaced_login}, context
    )

    for result in (first, second, other_credential):
        assert not result.is_error, result.output
        assert "Synthetic thread title" in result.output
        assert "First reply." in result.output
        assert result.metadata["backend"] == "browser"
        assert result.metadata["login_adapter"] == "reddit"
    assert first.metadata["login"] == {"adapter": "reddit", "performed": True, "outcome": "ok"}
    assert second.metadata["login"] == {"adapter": "reddit", "performed": False}
    assert other_credential.metadata["login"]["performed"] is True
    assert replaced.is_error
    assert replaced.metadata["login"]["outcome"] == "bad_credentials"
    assert len(site.login_bodies) == 3
    # The credentialed path never tries the anonymous direct fetch.
    assert direct.calls == []
    assert PASSWORD not in str(first.metadata)


@pytest.mark.asyncio
async def test_rejected_login_is_reported_once_without_a_retry(
    manager: BrowserManager, serve: Any, local_reddit: Any, direct: _NoDirect
) -> None:
    site = serve()
    url = local_reddit(site)

    result = await handlers.handle_web_fetch(
        {
            "url": url,
            "credential_ref": "$credential:reddit",
            "login": _login(site, password="wrong-synthetic"),
        },
        _Context({}, manager),
    )

    assert result.is_error
    assert result.metadata["browser_failure_category"] == "login_bad_credentials"
    assert "bad_credentials" in result.output
    assert "wrong-synthetic" not in result.output + str(result.metadata)
    assert len(site.login_bodies) == 1


@pytest.mark.asyncio
async def test_captcha_on_the_login_page_is_solved_then_the_login_is_tried_again(
    manager: BrowserManager, serve: Any, local_reddit: Any, direct: _NoDirect
) -> None:
    site = serve(captcha=True)
    url = local_reddit(site)
    solves: list[Any] = []

    async def solve(session: Any, *, solver: Any, **_kwargs: Any) -> CaptchaSolveOutcome:
        if not site.captcha or not session.page.url.endswith("/login/"):
            return CaptchaSolveOutcome(solved=False, rounds=0, provider=None, failure="unsupported")
        solves.append(solver)
        site.captcha = False  # The solved captcha lets the login form through.
        return CaptchaSolveOutcome(solved=True, rounds=1, provider="recaptcha")

    async def solver(_params: dict[str, Any]) -> dict[str, Any]:
        raise AssertionError("the stubbed solve does not call the solver")

    with patch.object(session_fetch, "solve_captcha", side_effect=solve):
        result = await handlers.handle_web_fetch(
            {"url": url, "credential_ref": "$credential:reddit", "login": _login(site)},
            _Context({CAPTCHA_SOLVE_RPC_KEY: solver}, manager),
        )

    assert not result.is_error, result.output
    assert solves == [solver]
    assert result.metadata["browser_captcha"]["state"] == "solved"
    assert result.metadata["login"]["outcome"] == "ok"
    assert len(site.login_bodies) == 1


@pytest.mark.asyncio
async def test_captcha_shown_after_the_login_blocks_the_read(
    manager: BrowserManager,
    serve: Any,
    local_reddit: Any,
    monkeypatch: pytest.MonkeyPatch,
    direct: _NoDirect,
) -> None:
    # Signed in, the thread page is a captcha wall; its JSON would still answer.
    site = serve(signed_in_thread_page=(200, _CAPTCHA_PAGE))
    url = local_reddit(site)
    monkeypatch.setattr(captcha_module, "_RECAPTCHA_HOSTS", frozenset({"127.0.0.1"}))

    result = await handlers.handle_web_fetch(
        {"url": url, "credential_ref": "$credential:reddit", "login": _login(site)},
        _Context({}, manager),
    )

    assert result.is_error
    assert result.metadata["browser_failure_category"] == "captcha_required", result.output
    assert result.metadata["login"]["outcome"] == "ok"
    assert site.thread_queries == []


@pytest.mark.asyncio
async def test_signed_in_not_found_thread_page_is_an_error_although_its_json_answers(
    manager: BrowserManager, serve: Any, local_reddit: Any, direct: _NoDirect
) -> None:
    not_found = (
        b"<!doctype html><title>Page not found</title><main><h1>Sorry, this post was removed"
        b"</h1>" + b"<p>Browse other communities for similar threads and discussions.</p>" * 40
    )
    site = serve(signed_in_thread_page=(404, not_found))
    url = local_reddit(site)

    result = await handlers.handle_web_fetch(
        {"url": url, "credential_ref": "$credential:reddit", "login": _login(site)},
        _Context({}, manager),
    )

    assert result.is_error
    assert result.metadata["browser_navigation_status"] == 404, result.output
    assert result.metadata["login"]["outcome"] == "ok"
    assert site.thread_queries == []


@pytest.mark.asyncio
async def test_signed_in_thread_shell_that_moves_to_a_not_found_page_is_an_error(
    manager: BrowserManager, serve: Any, local_reddit: Any, direct: _NoDirect
) -> None:
    # The signed-in thread page is a thin shell that leaves for a removed-post
    # page while it would be hydrating; the thread's JSON would still answer.
    shell = (
        b"<!doctype html><title>Loading</title><script>"
        b"setTimeout(() => location.replace('/r/example/removed/'), 500);</script>"
    )
    removed = (
        b"<!doctype html><title>Page not found</title><main><h1>This post was removed</h1>"
        + b"<p>Browse other communities for similar threads and discussions.</p>" * 40
        + b"</main>"
    )
    site = serve(signed_in_thread_page=(200, shell), pages={"/r/example/removed/": (404, removed)})
    url = local_reddit(site)

    result = await handlers.handle_web_fetch(
        {"url": url, "credential_ref": "$credential:reddit", "login": _login(site)},
        _Context({}, manager),
    )

    assert result.is_error
    assert result.metadata["browser_navigation_status"] == 404, result.output
    assert site.thread_queries == []


@pytest.mark.asyncio
async def test_anonymous_reddit_thread_uses_the_browser_not_the_http_adapter(
    manager: BrowserManager, serve: Any, local_reddit: Any, direct: _NoDirect
) -> None:
    site = serve(everyone_logged_in=True)
    url = local_reddit(site)

    result = await handlers.handle_web_fetch({"url": url}, _Context({}, manager))

    assert not result.is_error, result.output
    assert "Synthetic thread title" in result.output
    assert result.metadata["browser_session_fetch"] == "reddit_thread"
    assert "login" not in result.metadata
    assert direct.calls == []


@pytest.mark.asyncio
async def test_rendered_thread_fallback_keeps_the_extraction_options(
    manager: BrowserManager, serve: Any, local_reddit: Any, direct: _NoDirect
) -> None:
    site = serve()  # Its thread JSON refuses anonymous readers.
    url = local_reddit(site)
    context = _Context({}, manager)

    with_media = await handlers.handle_web_fetch({"url": url}, context)
    without_media = await handlers.handle_web_fetch({"url": url, "include_media": "none"}, context)

    for result in (with_media, without_media):
        assert not result.is_error, result.output
        assert "Synthetic thread page" in result.output
    assert with_media.metadata["extracted_document"]["images"]
    assert without_media.metadata["extracted_document"]["images"] == []


@pytest.mark.asyncio
async def test_credential_for_a_plain_http_url_is_refused(direct: _NoDirect) -> None:
    result = await handlers.handle_web_fetch(
        {
            "url": "http://www.reddit.com/r/example/",
            "credential_ref": "$credential:reddit",
            "auth_state": {"cookies": []},
        },
        _Context({}, BrowserManager(enabled=True)),
    )

    assert result.is_error
    assert result.metadata["browser_failure_category"] == "credential_url_scheme"
    assert direct.calls == []


@pytest.mark.asyncio
async def test_anonymous_reddit_thread_without_a_browser_uses_the_backend_chain(
    serve: Any, local_reddit: Any, direct: _NoDirect
) -> None:
    site = serve()
    url = local_reddit(site)

    result = await handlers.handle_web_fetch({"url": url}, _Context({}, None))

    assert not result.is_error
    assert direct.calls == [url]


class _StateSite:
    """A page that shows what the profile's cookie and localStorage hold."""

    def __init__(self) -> None:
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    @staticmethod
    def _handler() -> type[BaseHTTPRequestHandler]:
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: object) -> None:
                return

            def do_GET(self) -> None:
                port = self.server.server_address[1]
                if self.path.startswith("/recaptcha/api2/anchor"):
                    self._send(200, b"<!doctype html><body>captcha widget</body>")
                    return
                if self.path == "/article-with-comment-captcha":
                    # A readable article; its comment form carries a captcha
                    # widget from another origin (the captcha provider).
                    self._send(
                        200,
                        (
                            "<!doctype html><title>Members article</title><main><article>"
                            "<h1>Members article</h1>"
                            + "<p>Members article paragraph with enough words to read.</p>"
                            * 60
                            + "</article><form><textarea></textarea>"
                            f'<iframe src="http://localhost:{port}/recaptcha/api2/anchor?k=k" '
                            'style="width:304px;height:78px;border:0"></iframe></form></main>'
                        ).encode(),
                    )
                    return
                if self.path == "/short-captcha":
                    self._send(
                        200,
                        (
                            "<!doctype html><title>Check</title><p>Confirm you are human.</p>"
                            f'<iframe src="http://localhost:{port}/recaptcha/api2/anchor?k=k" '
                            'style="width:304px;height:78px;border:0"></iframe>'
                        ).encode(),
                    )
                    return
                cleared = "clearance=granted" in (self.headers.get("Cookie") or "")
                if self.path == "/gated?captcha=1":
                    # The solved captcha form's own answer is a block page, but
                    # it grants clearance: the next load of the page is served.
                    body = (
                        b"<!doctype html><title></title>"
                        b"<p>You've been blocked by network security.</p>"
                    )
                    self.send_response(403)
                    self.send_header("Set-Cookie", "clearance=granted; Path=/")
                    self.send_header("Content-Type", "text/html")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                if self.path == "/gated" and not cleared:
                    self._send(
                        200,
                        (
                            "<!doctype html><title>Prove your humanity</title>"
                            "<p>Prove your humanity to continue.</p>"
                            '<form id="gate" action="/gated"><input type="hidden" '
                            'name="captcha" value="1">'
                            f'<iframe src="http://localhost:{port}/recaptcha/api2/anchor?k=k" '
                            'style="width:304px;height:78px;border:0"></iframe></form>'
                        ).encode(),
                    )
                    return
                if self.path == "/gated":
                    self._send(
                        200,
                        (
                            "<!doctype html><title>Gated thread</title><main><article>"
                            "<h1>Gated thread</h1>"
                            + "<p>Gated thread paragraph with enough words to read.</p>" * 60
                            + "</article></main>"
                        ).encode(),
                    )
                    return
                if self.path.startswith("/missing"):
                    # A branded not-found page: plenty of text, HTTP 404.
                    self._send(
                        404,
                        (
                            "<!doctype html><title>Not found</title><main><article>"
                            "<h1>We could not find that page</h1>"
                            + "<p>Browse our members area for other articles and guides.</p>" * 40
                            + "</article></main>"
                        ).encode(),
                    )
                    return
                signed_in = "sid=state-cookie-synthetic" in (self.headers.get("Cookie") or "")
                cookie_line = "Cookie session present." if signed_in else "No cookie session."
                body = (
                    "<!doctype html><title>Account</title><main><article><h1>Account</h1>"
                    f"<p>{cookie_line}</p><p id='stored'></p>"
                    + "<p>Account page text that is long enough to be extracted as content.</p>"
                    * 12
                    + "</article></main><script>document.getElementById('stored').textContent ="
                    " 'Stored plan: ' + localStorage.getItem('plan');</script>"
                ).encode()
                self._send(200, body)

            def _send(self, status: int, body: bytes) -> None:
                self.send_response(status)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        return Handler


@pytest.fixture
def state_site(monkeypatch: pytest.MonkeyPatch) -> Iterator[_StateSite]:
    site = _StateSite()
    threading.Thread(target=site.server.serve_forever, daemon=True).start()
    monkeypatch.setattr(session_fetch, "sanitise_url", lambda url: url)
    monkeypatch.setattr(browser_backend, "sanitise_url", lambda url: url)
    try:
        yield site
    finally:
        site.server.shutdown()
        site.server.server_close()


def _with_saved_state(url: str) -> dict[str, Any]:
    return {"url": url, "credential_ref": "$credential:state", "auth_state": {"cookies": []}}


@pytest.mark.asyncio
async def test_signed_in_article_with_a_comment_form_captcha_is_read(
    manager: BrowserManager,
    state_site: _StateSite,
    monkeypatch: pytest.MonkeyPatch,
    direct: _NoDirect,
) -> None:
    # The widget frame counts as reCAPTCHA; no solver is bound to the call.
    monkeypatch.setattr(captcha_module, "_RECAPTCHA_HOSTS", frozenset({"localhost"}))

    result = await handlers.handle_web_fetch(
        _with_saved_state(f"{state_site.base}/article-with-comment-captcha"),
        _Context({}, manager),
    )

    assert not result.is_error, result.output
    assert "Members article paragraph" in result.output
    assert "browser_captcha" not in result.metadata


async def _solve_by_submitting_the_gate(session: Any, **_kwargs: Any) -> CaptchaSolveOutcome:
    """A captcha solve that ends, as a real one does, with the gate submitting its form."""
    await session.page.evaluate("() => setTimeout(() => document.getElementById('gate').submit())")
    return CaptchaSolveOutcome(solved=True, rounds=1, provider="recaptcha")


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["session", "backend"])
async def test_page_behind_a_solved_captcha_is_read_when_the_gate_answers_with_a_block_page(
    manager: BrowserManager,
    state_site: _StateSite,
    monkeypatch: pytest.MonkeyPatch,
    direct: _NoDirect,
    path: str,
) -> None:
    monkeypatch.setattr(captcha_module, "_RECAPTCHA_HOSTS", frozenset({"localhost"}))
    monkeypatch.setattr(browser_backend, "solve_captcha", _solve_by_submitting_the_gate)
    url = f"{state_site.base}/gated"
    # The session path runs credentialed fetches; the browser fetch backend the
    # rest. Both solve a blocking captcha through the backend's solve step.
    arguments = _with_saved_state(url) if path == "session" else {"url": url, "backend": "browser"}

    result = await handlers.handle_web_fetch(arguments, _Context({}, manager))

    assert not result.is_error, result.output
    assert "Gated thread paragraph" in result.output
    assert result.metadata["browser_captcha"]["state"] == "solved"
    assert direct.calls == []


@pytest.mark.asyncio
async def test_branded_not_found_page_is_an_error(
    manager: BrowserManager, state_site: _StateSite, direct: _NoDirect
) -> None:
    result = await handlers.handle_web_fetch(
        _with_saved_state(f"{state_site.base}/missing"), _Context({}, manager)
    )

    assert result.is_error
    assert result.metadata["browser_navigation_status"] == 404
    assert "HTTP 404" in result.output
    assert direct.calls == []


@pytest.mark.asyncio
async def test_short_timeout_still_reports_a_captcha_page_as_a_captcha(
    manager: BrowserManager,
    state_site: _StateSite,
    monkeypatch: pytest.MonkeyPatch,
    direct: _NoDirect,
) -> None:
    monkeypatch.setattr(captcha_module, "_RECAPTCHA_HOSTS", frozenset({"localhost"}))

    result = await handlers.handle_web_fetch(
        {**_with_saved_state(f"{state_site.base}/short-captcha"), "timeout": 6},
        _Context({}, manager),
    )

    assert result.is_error
    assert result.metadata["browser_failure_category"] == "captcha_required", result.output


@pytest.mark.asyncio
async def test_saved_auth_state_restores_cookies_and_local_storage_into_the_profile(
    manager: BrowserManager, state_site: _StateSite, direct: _NoDirect
) -> None:
    site = state_site
    auth_state = {
        "cookies": [
            {
                "name": "sid",
                "value": "state-cookie-synthetic",
                "domain": "127.0.0.1",
                "path": "/",
                "expires": -1,
                "httpOnly": True,
                "secure": False,
                "sameSite": "Lax",
            }
        ],
        "origins": [{"origin": site.base, "localStorage": [{"name": "plan", "value": "gold"}]}],
    }
    result = await handlers.handle_web_fetch(
        {
            "url": f"{site.base}/account",
            "credential_ref": "$credential:state",
            "auth_state": auth_state,
        },
        _Context({}, manager),
    )

    assert not result.is_error, result.output
    assert "Cookie session present." in result.output
    assert "Stored plan: gold" in result.output
    assert direct.calls == []


@pytest.mark.asyncio
async def test_login_without_an_adapter_for_the_site_is_refused(direct: _NoDirect) -> None:
    result = await handlers.handle_web_fetch(
        {
            "url": "https://news.example.org/members",
            "credential_ref": "$credential:news",
            "login": {
                "username": USERNAME,
                "password": PASSWORD,
                "binding": {"domain": "example.org"},
            },
        },
        _Context({}, BrowserManager(enabled=True)),
    )

    assert result.is_error
    assert result.output == (
        "No login adapter for news.example.org; save a browser_storage_state credential instead."
    )
    assert direct.calls == []


async def _unsolved_captcha(*_args: Any, **_kwargs: Any) -> ToolResult:
    return ToolResult(
        output="The site requires a human-verification captcha (recaptcha).",
        is_error=True,
        metadata={"browser_failure_category": "captcha_required"},
    )


async def _must_not_run(*_args: Any, **_kwargs: Any) -> ToolResult:
    raise AssertionError("the browser session fetch must not run")


@pytest.mark.asyncio
@pytest.mark.parametrize("timeout", [None, 1], ids=["default-timeout", "one-second"])
async def test_failed_browser_reddit_thread_continues_with_the_rest_of_the_chain(
    serve: Any, local_reddit: Any, direct: _NoDirect, timeout: int | None
) -> None:
    url = local_reddit(serve())
    arguments: dict[str, Any] = {"url": url}
    if timeout is not None:
        arguments["timeout"] = timeout

    with patch.object(session_fetch.BrowserSessionFetch, "fetch", _unsolved_captcha):
        result = await handlers.handle_web_fetch(
            arguments, _Context({}, BrowserManager(enabled=True))
        )

    assert not result.is_error, result.output
    assert direct.calls == [url]
    assert result.metadata["backend"] == "direct"
    assert result.metadata["backends_attempted"] == ["browser", "direct"]
    assert result.metadata["fallback_reasons"] == {"browser": "error"}


@pytest.mark.asyncio
async def test_failed_browser_reddit_thread_is_reported_when_nothing_else_can_run(
    serve: Any, local_reddit: Any, direct: _NoDirect
) -> None:
    url = local_reddit(serve())
    # Tavily is in the order but has no key on this executor.
    context = _Context({"web_fetch_backends": ["browser", "tavily"]}, BrowserManager(enabled=True))

    with patch.object(session_fetch.BrowserSessionFetch, "fetch", _unsolved_captcha):
        result = await handlers.handle_web_fetch({"url": url}, context)

    assert result.is_error
    assert result.metadata["browser_failure_category"] == "captcha_required"
    assert result.metadata["backends_attempted"] == ["browser"]
    assert result.metadata["fallback_reasons"] == {"browser": "error", "tavily": "unavailable"}


class _Backend:
    """A fetch backend that answers ``result`` after ``delay`` seconds."""

    def __init__(self, result: ToolResult, delay: float = 0.0) -> None:
        self.result = result
        self.delay = delay
        self.calls: list[str] = []

    async def fetch(self, url: str, **_kwargs: Any) -> ToolResult:
        self.calls.append(url)
        await asyncio.sleep(self.delay)
        return self.result


def _backends(fakes: dict[str, _Backend]) -> Any:
    def resolve(metadata: dict[str, Any], name: str) -> Any:
        return fakes.get(name) or fetch_backend_for(metadata, name)

    return patch.object(handlers, "fetch_backend_for", side_effect=resolve)


@pytest.mark.asyncio
async def test_failed_browser_reddit_thread_tries_every_remaining_backend(
    serve: Any, local_reddit: Any
) -> None:
    url = local_reddit(serve())
    tavily = _Backend(ToolResult(output="Tavily could not extract the page.", is_error=True))
    direct = _Backend(ToolResult(output="Thread read over HTTP. " * 40))
    context = _Context(
        {"web_fetch_backends": ["browser", "tavily", "direct"]}, BrowserManager(enabled=True)
    )

    with (
        patch.object(session_fetch.BrowserSessionFetch, "fetch", _unsolved_captcha),
        _backends({"tavily": tavily, "direct": direct}),
    ):
        result = await handlers.handle_web_fetch({"url": url}, context)

    assert not result.is_error, result.output
    assert tavily.calls == [url]
    assert direct.calls == [url]
    assert result.metadata["backend"] == "direct"
    assert result.metadata["backends_attempted"] == ["browser", "tavily", "direct"]
    assert result.metadata["fallback_reasons"] == {"browser": "error", "tavily": "error"}


@pytest.mark.asyncio
async def test_backends_after_a_failed_browser_attempt_share_the_call_deadline(
    serve: Any, local_reddit: Any
) -> None:
    url = local_reddit(serve())
    timeout = 4
    # The browser attempt fails after 0.9 s; the direct slot frees at 2.7 s and
    # the direct fetch then hangs.
    direct = _Backend(ToolResult(output="too late"), delay=3600)
    controller = WebConcurrencyController(
        WebConcurrencySettings(global_cap=8, per_host_cap=8, backend_caps={"direct": 1})
    )
    context = _Context({}, BrowserManager(enabled=True))
    context.shared_runtime_metadata[WEB_CONCURRENCY_KEY] = controller

    async def fail_after_a_second(*args: Any, **kwargs: Any) -> ToolResult:
        await asyncio.sleep(0.9)
        return await _unsolved_captcha(*args, **kwargs)

    async def hold_direct_slot() -> None:
        async with controller.acquire(backend="direct", host="127.0.0.1", op="fetch"):
            await asyncio.sleep(2.7)

    holder = asyncio.create_task(hold_direct_slot())
    await asyncio.sleep(0)
    started = time.monotonic()
    with (
        patch.object(session_fetch.BrowserSessionFetch, "fetch", fail_after_a_second),
        _backends({"direct": direct}),
    ):
        result = await handlers.handle_web_fetch({"url": url, "timeout": timeout}, context)
    elapsed = time.monotonic() - started
    await holder

    assert result.is_error
    assert direct.calls == [url]
    assert result.metadata["fallback_reasons"] == {"browser": "error", "direct": "timeout"}
    # Admission and the fetch both come out of the call's own timeout.
    assert elapsed < timeout + 0.5


def test_web_tools_hard_timeout_covers_a_cancelled_browser_open() -> None:
    hard_limits = {
        tool.name: tool.timeout_seconds
        for tool in web_tool_definitions(["direct"], ["direct", "browser"])
    }

    # Longest budget, plus the browser manager's teardown of a cancelled open,
    # plus room to return a structured result.
    assert hard_limits["web_fetch"] >= MAX_WEB_TIMEOUT_SECONDS + _OPEN_TEARDOWN_SECONDS + 10


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("arguments", "runtime_metadata"),
    [
        ({"backend": "direct"}, {}),
        ({}, {"web_fetch_fallback_browser": False}),
        ({}, {"web_fetch_backends": ["direct"]}),
    ],
    ids=["direct-requested", "browser-fallback-disabled", "browser-not-active"],
)
async def test_reddit_thread_goes_to_the_browser_only_where_policy_allows(
    serve: Any,
    local_reddit: Any,
    direct: _NoDirect,
    arguments: dict[str, Any],
    runtime_metadata: dict[str, Any],
) -> None:
    url = local_reddit(serve())

    with patch.object(session_fetch.BrowserSessionFetch, "fetch", _must_not_run):
        result = await handlers.handle_web_fetch(
            {"url": url, **arguments},
            _Context(runtime_metadata, BrowserManager(enabled=True)),
        )

    assert not result.is_error, result.output
    assert direct.calls == [url]
    assert "browser" not in result.metadata["backends_attempted"]


class _StalledOpenManager:
    """A browser manager whose open never finishes and tears down slowly when cancelled."""

    def __init__(self, teardown_seconds: float) -> None:
        self.teardown_seconds = teardown_seconds
        self.cancelled = False

    async def open_session(self, **_kwargs: Any) -> Any:
        try:
            await asyncio.sleep(3600)
        except asyncio.CancelledError:
            self.cancelled = True
            await asyncio.shield(asyncio.sleep(self.teardown_seconds))
            raise

    async def close_session(self, *_args: Any, **_kwargs: Any) -> None:
        return None


@pytest.mark.asyncio
async def test_session_fetch_deadline_includes_admission_and_a_slow_cancelled_open(
    monkeypatch: pytest.MonkeyPatch, direct: _NoDirect
) -> None:
    timeout, admission_wait, teardown = 4, 1.5, 1.0
    manager = _StalledOpenManager(teardown_seconds=teardown)
    browser = BrowserFetchBackend(manager)  # type: ignore[arg-type]
    monkeypatch.setattr(handlers, "_browser_fallback_attempts", lambda _m: [("headless", browser)])
    controller = WebConcurrencyController(
        WebConcurrencySettings(global_cap=1, per_host_cap=1, backend_caps={"browser": 1})
    )
    context = _Context({}, None)
    context.shared_runtime_metadata[WEB_CONCURRENCY_KEY] = controller
    url = "https://members.example.org/page"

    async def hold_capacity() -> None:
        async with controller.acquire(backend="browser", host="members.example.org", op="fetch"):
            await asyncio.sleep(admission_wait)

    holder = asyncio.create_task(hold_capacity())
    await asyncio.sleep(0)
    started = time.monotonic()
    result = await handlers.handle_web_fetch(
        {**_with_saved_state(url), "timeout": timeout}, context
    )
    elapsed = time.monotonic() - started
    await holder

    assert result.is_error
    assert result.metadata["browser_failure_category"] == "browser_timeout"
    assert manager.cancelled
    # The call's budget covers the admission wait; only the cancelled open's
    # teardown may run past it.
    assert elapsed < timeout + teardown + 0.5


@pytest.mark.asyncio
async def test_credential_without_a_browser_is_refused(direct: _NoDirect) -> None:
    result = await handlers.handle_web_fetch(
        {
            "url": "https://www.reddit.com/r/example/",
            "credential_ref": "$credential:reddit",
            "auth_state": {"cookies": []},
        },
        _Context({}, None),
    )

    assert result.is_error
    assert result.metadata["browser_failure_category"] == "browser_unavailable"
    assert direct.calls == []


@pytest.mark.asyncio
async def test_credentials_are_refused_while_protocol_logging_is_on(
    monkeypatch: pytest.MonkeyPatch, direct: _NoDirect
) -> None:
    monkeypatch.setenv("DEBUG", "pw:api,pw:protocol")

    result = await handlers.handle_web_fetch(
        {
            "url": "https://www.reddit.com/r/example/",
            "credential_ref": "$credential:reddit",
            "login": {
                "username": USERNAME,
                "password": PASSWORD,
                "binding": {"domain": "reddit.com"},
            },
        },
        _Context({}, BrowserManager(enabled=True)),
    )

    assert result.is_error
    assert result.metadata["browser_failure_category"] == "credential_protocol_logging"
    assert direct.calls == []


@pytest.mark.parametrize(
    ("debug", "enabled"),
    [
        ("pw:protocol", True),
        ("pw:*", True),
        ("*", True),
        ("pw:api pw:protocol", True),
        ("pw:prot*", True),
        ("pw*", True),
        ("-pw:protocol", False),
        ("pw:api", False),
        ("pw:browser*", False),
        ("", False),
    ],
)
def test_protocol_logging_detection(debug: str, enabled: bool) -> None:
    assert session_fetch.protocol_logging_enabled({"DEBUG": debug}) is enabled
