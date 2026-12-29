"""BrowserSearchBackend against a fake BrowserManager serving engine-shaped pages."""

from __future__ import annotations

import asyncio
import hashlib
import itertools
import random
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest

from cognis.tools.executor.browser.captcha import CAPTCHA_SOLVER_OPTION, CaptchaSolveOutcome
from cognis.tools.executor.browser.human_timing import HumanTiming
from cognis.tools.executor.browser.manager import (
    BROWSER_MANAGER_KEY,
    BrowserLifecycleError,
    BrowserManager,
)
from cognis.tools.executor.browser.site_policy import SitePacingError
from cognis.tools.executor.web.backends import browser_search
from cognis.tools.executor.web.backends.browser_search import (
    BrowserSearchBackend,
    SearchQuery,
    build_engine_url,
    get_browser_search_backend,
    merge_results,
)
from cognis.tools.executor.web.backends.serp import SerpResult

OWNER = {"user_email": "alice@example.org", "execution_scope_id": "scope-1"}


def _google_html(urls: list[str]) -> str:
    items = "".join(
        f"<div data-hveid='{i}'><a href='{url}'><h3>G{i}</h3></a>"
        f"<div class='VwiC3b'>google snippet {i}</div></div>"
        for i, url in enumerate(urls)
    )
    return f"<div id='rso'>{items}</div>"


def _ddg_html(urls: list[str]) -> str:
    return "".join(
        f"<div class='result'><a class='result__a' href='{url}'>D{i}</a>"
        f"<a class='result__snippet'>ddg snippet {i}</a></div>"
        for i, url in enumerate(urls)
    )


def _startpage_html(urls: list[str]) -> str:
    items = "".join(
        f"<div class='result'><a class='result-title' href='{url}'><h2>S{i}</h2></a></div>"
        for i, url in enumerate(urls)
    )
    return f"<div class='w-gl'>{items}</div>"


def _brave_news_html(urls: list[str]) -> str:
    return "".join(
        f"<div data-type='news'><a href='{url}'><div class='title'>B{i}</div></a></div>"
        for i, url in enumerate(urls)
    )


Page = tuple[str, str, int]  # html, final url, status


class _FakeRequest:
    def __init__(self, targets: dict[str, str]) -> None:
        self._targets = targets
        self.disposed: list[str] = []

    async def get(self, url: str, **_: Any) -> Any:
        location = self._targets.get(url)

        class _Response:
            headers = {"location": location} if location else {}

            async def text(self) -> str:
                return ""

            async def dispose(self) -> None:
                disposed.append(url)

        disposed = self.disposed
        return _Response()


class _FakeResponse:
    def __init__(self, url: str, status: int) -> None:
        self.url = url
        self.status = status
        self.ok = status < 400


class _FakeMouse:
    def __init__(self, events: list[str]) -> None:
        self._events = events

    async def move(self, x: float, y: float, **_: Any) -> None:
        self._events.append("move")

    async def wheel(self, delta_x: float, delta_y: float) -> None:
        self._events.append("wheel")


class _FakePage:
    viewport_size = {"width": 1280, "height": 800}

    def __init__(self, session_id: str, manager: _FakeManager) -> None:
        self.html = ""
        self.url = "about:blank"
        self.dead = False
        self.mouse = _FakeMouse(manager.page_events)
        self._session_id = session_id
        self._manager = manager

    async def goto(self, url: str, **_: Any) -> _FakeResponse:
        if self.dead:
            raise RuntimeError("Target page, context or browser has been closed")
        engine = self._session_id.split("-")[2]
        self._manager.navigations.append((engine, url))
        self._manager.navigated_at.append(asyncio.get_running_loop().time())
        if self._manager.stall_loop_after_first_load and len(self._manager.navigations) == 1:
            # Shortly after the first load, hold the whole event loop, so
            # callers already sleeping for their turn wake up late.
            asyncio.get_running_loop().call_later(
                0.05, time.sleep, self._manager.stall_loop_after_first_load
            )
        self._manager.loading += 1
        self._manager.max_concurrent_loads = max(
            self._manager.max_concurrent_loads, self._manager.loading
        )
        try:
            delay = self._manager.delays.get(engine, 0.0)
            if delay:
                await asyncio.sleep(delay)
        finally:
            self._manager.loading -= 1
        self.html, self.url, status = self._manager.responder(engine, url)
        return _FakeResponse(self.url, status)

    def is_closed(self) -> bool:
        return self.dead

    async def wait_for_selector(self, *_: Any, **__: Any) -> None:
        return None

    async def content(self) -> str:
        self._manager.page_events.append("read")
        return self.html

    @property
    def frames(self) -> list[Any]:
        return [_FakeFrame(url, labels, self) for url, labels in self._manager.consent_frames]

    def get_by_role(self, role: str, *, name: str, exact: bool) -> Any:
        return _consent_locator(self._manager, self, self._manager.consent_buttons, name)

    async def wait_for_load_state(self, *_: Any, **__: Any) -> None:
        return None


class _FakeFrame:
    def __init__(self, url: str, labels: set[str], page: _FakePage) -> None:
        self.url = url
        self._labels = labels
        self._page = page

    def get_by_role(self, role: str, *, name: str, exact: bool) -> Any:
        return _consent_locator(self._page._manager, self._page, self._labels, name)


def _consent_locator(manager: _FakeManager, page: _FakePage, labels: set[str], name: str) -> Any:
    class _Locator:
        first = None

        async def count(self) -> int:
            return int(name in labels)

        async def is_visible(self) -> bool:
            return True

        async def click(self, **_: Any) -> None:
            manager.consent_clicks.append(name)
            manager.consented = True
            page.url = "https://www.google.com/"

    locator = _Locator()
    locator.first = locator  # type: ignore[assignment]
    return locator


class _FakeSession:
    def __init__(self, session_id: str, manager: _FakeManager, targets: dict[str, str]) -> None:
        self.page = _FakePage(session_id, manager)
        self.navigation_status: int | None = None
        self.context = type("_Context", (), {"request": _FakeRequest(targets)})()
        self.owner_scope = ""
        self.pointer_position: tuple[float, float] | None = None
        self.input_lock = asyncio.Lock()


class _FakeSiteGuard:
    """Records site admissions; ``refuse`` makes every admission fail."""

    def __init__(self) -> None:
        self.admitted: list[tuple[str, str]] = []
        self.refuse: SitePacingError | None = None

    async def before_action(self, *, url: str, session_id: str, holder_active: Any) -> float:
        if self.refuse is not None:
            raise self.refuse
        self.admitted.append((session_id, url))
        return 0.0

    def take_refusal(self, session_id: str) -> SitePacingError | None:
        return None


class _FakeManager:
    """Mimics the BrowserManager surface the backend uses, including its pool rules."""

    enabled = True
    headed_allowed = False
    auto_consent = "accept"
    auto_consent_disabled_domains: list[str] = []
    max_sessions = 8

    def __init__(
        self,
        responder: Callable[[str, str], Page],
        *,
        delays: dict[str, float] | None = None,
        open_delays: dict[str, float] | None = None,
        redirect_targets: dict[str, str] | None = None,
    ) -> None:
        self.responder = responder
        # Seconds a navigation (delays) or a Chrome launch (open_delays) takes.
        self.delays = delays or {}
        self._open_delays = open_delays or {}
        self._targets = redirect_targets or {}
        self.opened: list[dict[str, Any]] = []
        self.navigations: list[tuple[str, str]] = []
        self.navigated_at: list[float] = []
        self.loading = 0
        self.max_concurrent_loads = 0
        # Pointer moves, wheel notches and HTML reads, in order.
        self.page_events: list[str] = []
        self.stall_loop_after_first_load = 0.0
        # (frame url, button labels) of consent frames inside the page.
        self.consent_frames: list[tuple[str, set[str]]] = []
        self.consent_buttons: set[str] = set()
        self.consent_clicks: list[str] = []
        self.consented = False
        self.sessions: dict[str, _FakeSession] = {}
        # Pool slots held by something other than search sessions.
        self.other_slots = 0
        self.opening = 0
        self.closed: list[str] = []
        self.cancelled_opens = 0
        # Seconds a close takes; the session stays registered until it ends.
        self.close_seconds = 0.0
        self.closing: set[str] = set()
        self.site_guard = _FakeSiteGuard()

    def session_active_on_site(self, session_id: str, site: str) -> bool:
        return False

    @property
    def active_session_count(self) -> int:
        return len(self.sessions) + self.other_slots

    def _pool_full(self) -> bool:
        return self.active_session_count + self.opening >= self.max_sessions

    async def open_session(self, **kwargs: Any) -> _FakeSession:
        self.opened.append(kwargs)
        session_id = kwargs["session_id"]
        if session_id in self.sessions or session_id in self.closing:
            raise RuntimeError(f"Browser session already exists: {session_id}")
        if kwargs.get("wait_for_slot"):
            deadline = asyncio.get_running_loop().time() + kwargs["wait_timeout_seconds"]
            while self._pool_full():
                if asyncio.get_running_loop().time() >= deadline:
                    raise TimeoutError("Timed out waiting for browser session slot")
                await asyncio.sleep(0.01)
        elif self._pool_full():
            raise RuntimeError("Browser session limit exceeded")
        self.opening += 1
        try:
            delay = self._open_delays.get(session_id.split("-")[2], 0.0)
            if delay:
                await asyncio.sleep(delay)
        except asyncio.CancelledError:
            self.cancelled_opens += 1
            raise
        finally:
            self.opening -= 1
        session = _FakeSession(session_id, self, self._targets)
        session.owner_scope = kwargs["owner"].execution_scope_id
        self.sessions[session_id] = session
        return session

    async def list_sessions(self, *, owner: Any) -> list[dict[str, Any]]:
        return [
            {"session_id": session_id}
            for session_id, session in self.sessions.items()
            if session.owner_scope == owner.execution_scope_id
        ]

    async def get_live_session(self, session_id: str, **_: Any) -> _FakeSession:
        session = self.sessions.get(session_id)
        if session is None:
            raise BrowserLifecycleError("browser_session_missing", "missing")
        return session

    async def ensure_site_route(self, session: Any, url: str) -> None:
        return None

    @staticmethod
    def record_navigation_response(session: Any, response: Any, *, requested_url: str) -> None:
        session.navigation_status = response.status

    async def close_session(self, session_id: str, **__: Any) -> bool:
        # Like BrowserManager: the session leaves the live set at once and
        # stays "closing" (blocking a reopen of its id) until Chrome is done.
        if self.sessions.pop(session_id, None) is None:
            return False
        self.closed.append(session_id)
        self.closing.add(session_id)
        try:
            if self.close_seconds:
                await asyncio.sleep(self.close_seconds)
        finally:
            self.closing.discard(session_id)
        return True


def _pages(**engines: Page) -> Callable[[str, str], Page]:
    def responder(engine: str, url: str) -> Page:
        return engines[engine]

    return responder


def _backend(manager: _FakeManager, **kwargs: Any) -> BrowserSearchBackend:
    kwargs.setdefault("min_interval_seconds", 0.0)
    kwargs.setdefault("timing", HumanTiming("off"))
    return BrowserSearchBackend(manager, **kwargs)  # type: ignore[arg-type]


def _urls(result: Any) -> list[str]:
    return [str(item["url"]) for item in result.metadata["normalized_results"]]


async def test_runs_first_two_engines_in_parallel_and_merges_by_rank_fusion() -> None:
    manager = _FakeManager(
        _pages(
            google=(
                _google_html(["https://a.example.org/", "https://b.example.org/?srsltid=x"]),
                "https://www.google.com/search?q=x",
                200,
            ),
            duckduckgo=(
                _ddg_html(["https://b.example.org/", "https://c.example.org/"]),
                "https://html.duckduckgo.com/html/?q=x",
                200,
            ),
        ),
        delays={"google": 0.2, "duckduckgo": 0.2},
    )
    backend = _backend(manager)

    result = await backend.search(
        "widgets", num_results=3, options={"_browser_profile_owner": OWNER}
    )

    assert not result.is_error
    assert manager.max_concurrent_loads == 2
    # b is ranked by both engines (1/62 + 1/61) and beats a (1/61) and c (1/62).
    assert _urls(result) == [
        "https://b.example.org/",
        "https://a.example.org/",
        "https://c.example.org/",
    ]
    first = result.metadata["normalized_results"][0]
    assert first["engines"] == ["google", "duckduckgo"]
    assert "Source engine: google, duckduckgo" in result.output
    assert result.metadata["provider"] == "browser"
    assert result.metadata["browser_fetch_mode"] == "headless"
    assert result.metadata["search_engines_attempted"] == ["google", "duckduckgo"]
    assert sorted(result.metadata["search_engines_succeeded"]) == ["duckduckgo", "google"]
    assert {opened["profile_id"] for opened in manager.opened} == {
        opened["session_id"] for opened in manager.opened
    }
    assert all(opened["profile_mode"] == "persistent_local" for opened in manager.opened)
    assert all(opened["headless"] is True for opened in manager.opened)
    assert all(opened["owner"].user_email == "alice@example.org" for opened in manager.opened)


async def test_captcha_falls_back_to_next_engine_and_cools_down() -> None:
    clock = [1000.0]
    manager = _FakeManager(
        _pages(
            google=("<html>sorry</html>", "https://www.google.com/sorry/index", 429),
            duckduckgo=(
                _ddg_html(["https://d.example.org/"]),
                "https://html.duckduckgo.com/html/",
                200,
            ),
            brave=("", "https://search.brave.com/search", 200),
            startpage=(
                _startpage_html(["https://s.example.org/"]),
                "https://www.startpage.com/do/search",
                200,
            ),
        )
    )
    backend = _backend(manager, clock=lambda: clock[0], captcha_cooldown_seconds=600)

    first = await backend.search("widgets", options={"_browser_profile_owner": OWNER})

    assert not first.is_error
    # Brave serves news only, so Startpage replaces the blocked Google.
    assert first.metadata["search_engines_attempted"] == ["google", "duckduckgo", "startpage"]
    assert first.metadata["search_engine_failures"] == {"google": "captcha"}
    assert sorted(_urls(first)) == ["https://d.example.org/", "https://s.example.org/"]

    second = await backend.search("widgets", options={"_browser_profile_owner": OWNER})
    assert second.metadata["search_engine_failures"] == {"google": "cooldown"}
    assert "google" not in second.metadata["search_engines_attempted"]

    clock[0] += 601
    third = await backend.search("widgets", options={"_browser_profile_owner": OWNER})
    assert "google" in third.metadata["search_engines_attempted"]


async def test_all_engines_blocked_is_an_error_with_categories() -> None:
    blocked = ("<title>Just a moment...</title>", "https://example.org/", 403)
    manager = _FakeManager(
        _pages(google=blocked, duckduckgo=blocked, brave=blocked, startpage=blocked)
    )

    result = await _backend(manager).search("widgets", options={})

    assert result.is_error
    assert result.metadata["search_engine_failures"] == {
        "google": "captcha",
        "duckduckgo": "captcha",
        "startpage": "captcha",
    }


async def test_empty_pages_return_non_error_empty_result() -> None:
    empty = ("<html></html>", "https://example.org/", 200)
    manager = _FakeManager(_pages(google=empty, duckduckgo=empty, startpage=empty))

    result = await _backend(manager).search("widgets", options={})

    assert not result.is_error
    assert result.metadata["normalized_results"] == []
    assert result.metadata["search_engine_failures"] == {
        "google": "parse_empty",
        "duckduckgo": "parse_empty",
        "startpage": "parse_empty",
    }


async def test_deadline_cancels_slow_engines() -> None:
    manager = _FakeManager(
        _pages(
            google=(_google_html(["https://a.example.org/"]), "https://www.google.com/", 200),
            duckduckgo=(_ddg_html(["https://b.example.org/"]), "https://html.duckduckgo.com/", 200),
        ),
        delays={"google": 5.0},
    )

    started = asyncio.get_running_loop().time()
    result = await _backend(manager, engines=("google", "duckduckgo")).search(
        "widgets", options={"timeout": 1.0}
    )
    elapsed = asyncio.get_running_loop().time() - started

    assert elapsed < 3.0  # returned at the budget, not after Google's 5 s page
    assert not result.is_error
    assert _urls(result) == ["https://b.example.org/"]
    assert result.metadata["search_engine_failures"] == {"google": "timeout"}


@pytest.mark.parametrize("mode", ["images", "videos"])
async def test_media_modes_are_not_supported(mode: str) -> None:
    manager = _FakeManager(_pages())

    result = await _backend(manager).search("widgets", options={"search_mode": mode})

    assert result.is_error
    assert "not supported by browser search" in result.output
    assert manager.opened == []


async def test_news_mode_uses_google_news_and_brave_news() -> None:
    manager = _FakeManager(
        _pages(
            google=(_google_html(["https://n1.example.org/"]), "https://www.google.com/", 200),
            brave=(_brave_news_html(["https://n2.example.org/"]), "https://search.brave.com/", 200),
        )
    )

    result = await _backend(manager).search("widgets", options={"search_mode": "news"})

    assert result.metadata["search_engines_attempted"] == ["google", "brave"]
    urls = {url for _engine, url in manager.navigations}
    assert any("tbm=nws" in url for url in urls)
    assert any(url.startswith("https://search.brave.com/news?q=widgets") for url in urls)


async def test_google_goto_links_are_resolved_and_domains_filtered() -> None:
    manager = _FakeManager(
        _pages(
            google=(
                _google_html(["/goto?url=TOKEN1", "/goto?url=TOKEN2", "/goto?url=TOKEN3"]),
                "https://www.google.com/search?q=x",
                200,
            ),
        ),
        redirect_targets={
            "https://www.google.com/goto?url=TOKEN1": "https://docs.example.org/a?utm_source=g",
            "https://www.google.com/goto?url=TOKEN2": "https://other.example.net/b",
        },
    )

    result = await _backend(manager, engines=("google",)).search(
        "widgets", options={"include_domains": ["example.org"]}
    )

    # TOKEN2 resolves outside the requested domain, TOKEN3 does not resolve.
    assert _urls(result) == ["https://docs.example.org/a"]


async def test_consent_interstitial_is_accepted_then_search_retried() -> None:
    def responder(engine: str, url: str) -> Page:
        if not manager.consented:
            return ("<html>consent</html>", "https://consent.google.com/ml?continue=x", 200)
        return (_google_html(["https://a.example.org/"]), url, 200)

    manager = _FakeManager(responder)
    manager.consent_buttons = {"Accept all"}

    result = await _backend(manager, engines=("google",)).search("widgets", options={})

    assert manager.consent_clicks == ["Accept all"]
    assert _urls(result) == ["https://a.example.org/"]
    assert len(manager.opened) == 1
    assert len(manager.navigations) == 2


async def test_consent_without_button_fails_engine() -> None:
    manager = _FakeManager(
        _pages(google=("<html/>", "https://consent.google.com/ml", 200)),
    )

    result = await _backend(manager, engines=("google",)).search("widgets", options={})

    assert result.is_error
    assert result.metadata["search_engine_failures"] == {"google": "consent_failed"}


def test_query_mapping_per_engine() -> None:
    query = SearchQuery(
        text="widgets",
        num_results=5,
        mode="web",
        time_range="week",
        include_domains=("a.example.org", "b.example.org"),
        exclude_domains=("spam.example.org",),
    )

    def params(url: str) -> dict[str, list[str]]:
        return parse_qs(urlsplit(url).query)

    google = params(build_engine_url("google", query))
    assert google["q"] == [
        "widgets (site:a.example.org OR site:b.example.org) -site:spam.example.org"
    ]
    assert google["tbs"] == ["qdr:w"]
    assert google["hl"] == ["en"]

    ddg = params(build_engine_url("duckduckgo", query))
    assert ddg["q"] == ["widgets site:a.example.org -site:spam.example.org"]
    assert ddg["df"] == ["w"]

    assert params(build_engine_url("brave", query))["tf"] == ["pw"]
    assert params(build_engine_url("startpage", query))["with_date"] == ["w"]


async def test_profiles_are_per_user_and_engine() -> None:
    manager = _FakeManager(
        _pages(google=(_google_html(["https://a.example.org/"]), "https://www.google.com/", 200))
    )
    backend = _backend(manager, engines=("google",))

    await backend.search("w", options={"_browser_profile_owner": OWNER})
    await backend.search("w", options={"_browser_profile_owner": {"user_email": "bob@example.org"}})
    await backend.search("w", options={"_browser_profile_owner": OWNER})

    # Alice's second search reuses her warm session; Bob gets his own profile.
    ids = [opened["profile_id"] for opened in manager.opened]
    assert len(ids) == 2
    assert ids[0] != ids[1]
    assert ids[0].startswith("web-search-google-")
    assert len(manager.navigations) == 3


def test_factory_requires_an_enabled_manager(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(browser_search, "_backend", None)
    monkeypatch.setattr(browser_search, "_backend_key", None)
    assert get_browser_search_backend({}) is None
    assert get_browser_search_backend({BROWSER_MANAGER_KEY: BrowserManager(enabled=False)}) is None

    manager = BrowserManager(enabled=True, headed_allowed=True)
    metadata = {
        BROWSER_MANAGER_KEY: manager,
        "web_browser_search_engines": ["duckduckgo", "unknown", "google"],
        "web_browser_search_parallel": 1,
    }
    backend = get_browser_search_backend(metadata)

    assert backend is not None
    assert backend.engines == ("duckduckgo", "google")
    assert backend.parallel == 1
    assert backend.mode == "headed"
    assert get_browser_search_backend(metadata) is backend


async def test_exhausted_budget_fails_without_opening_a_browser() -> None:
    manager = _FakeManager(_pages())

    result = await _backend(manager).search("widgets", options={"timeout": 0})

    assert result.is_error
    assert result.metadata["failure_category"] == "timeout"
    assert manager.opened == []


async def test_slow_session_open_is_not_cancelled_and_joins_the_warm_pool() -> None:
    manager = _FakeManager(
        _pages(google=(_google_html(["https://a.example.org/"]), "https://www.google.com/", 200)),
        open_delays={"google": 0.6},
    )
    backend = _backend(manager, engines=("google",))

    first = await backend.search("widgets", options={"timeout": 0.3})

    assert manager.opening == 1  # returned while Chrome was still launching
    assert first.metadata["search_engine_failures"] == {"google": "timeout"}
    # The Chrome launch was left to finish instead of being cancelled half way.
    assert manager.cancelled_opens == 0

    # A search during the launch waits for it rather than opening a second
    # browser on the same profile; afterwards the session is reused.
    second = await backend.search("widgets", options={"timeout": 5})

    assert _urls(second) == ["https://a.example.org/"]
    assert len(manager.opened) == 1
    assert manager.closed == []


async def test_one_empty_engine_and_one_timeout_is_an_empty_result() -> None:
    manager = _FakeManager(
        _pages(
            google=("<div id='rso'></div>", "https://www.google.com/", 200),
            duckduckgo=(_ddg_html(["https://b.example.org/"]), "https://html.duckduckgo.com/", 200),
        ),
        delays={"duckduckgo": 5.0},
    )

    result = await _backend(manager, engines=("google", "duckduckgo")).search(
        "widgets", options={"timeout": 0.5}
    )

    assert not result.is_error
    assert result.metadata["normalized_results"] == []
    assert result.metadata["search_engine_failures"] == {
        "google": "parse_empty",
        "duckduckgo": "timeout",
    }


async def test_server_error_page_is_a_failure_not_an_empty_answer() -> None:
    manager = _FakeManager(_pages(google=("<html>oops</html>", "https://www.google.com/", 502)))

    result = await _backend(manager, engines=("google",)).search("widgets", options={})

    assert result.is_error
    assert result.metadata["search_engine_failures"] == {"google": "http_error"}


async def test_unresolvable_google_links_are_a_failure() -> None:
    manager = _FakeManager(
        _pages(google=(_google_html(["/goto?url=T1"]), "https://www.google.com/search", 200))
    )

    result = await _backend(manager, engines=("google",)).search("widgets", options={})

    assert result.is_error
    assert result.metadata["search_engine_failures"] == {"google": "redirect_failed"}


class _FakeSolve:
    """Stands in for ``solve_captcha``: records solves and plays the gate's response."""

    def __init__(self, *, solved: bool, results_html: str | None = None) -> None:
        self.solved = solved
        self.results_html = results_html
        self.solvers: list[Any] = []
        self.active = 0
        self.max_active = 0

    async def __call__(
        self, session: Any, *, solver: Any, deadline: float, intensity: str
    ) -> CaptchaSolveOutcome:
        self.solvers.append(solver)
        self.active += 1
        self.max_active = max(self.max_active, self.active)
        try:
            await asyncio.sleep(0.05)
        finally:
            self.active -= 1
        if not self.solved:
            return CaptchaSolveOutcome(
                solved=False, rounds=1, provider="recaptcha", failure="model_failed"
            )
        if self.results_html is None:
            # The gate reports success but stays on the block page.
            return CaptchaSolveOutcome(solved=True, rounds=1, provider="recaptcha")
        # The solved gate submits and loads the result page it protected.
        session.page.html = self.results_html
        session.page.url = "https://www.google.com/search?q=widgets"
        session.navigation_status = 200
        return CaptchaSolveOutcome(solved=True, rounds=1, provider="recaptcha")


async def _call_solver(request: dict[str, Any]) -> dict[str, Any]:
    raise AssertionError("the backend hands the solver to solve_captcha only")


_SORRY = ("<html>sorry</html>", "https://www.google.com/sorry/index", 429)


async def test_engine_captcha_is_solved_with_the_calls_solver(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    solve = _FakeSolve(solved=True, results_html=_google_html(["https://a.example.org/"]))
    monkeypatch.setattr(browser_search, "solve_captcha", solve)
    manager = _FakeManager(_pages(google=_SORRY))
    backend = _backend(manager, engines=("google",), captcha_cooldown_seconds=600)

    result = await backend.search(
        "widgets",
        options={"_browser_profile_owner": OWNER, CAPTCHA_SOLVER_OPTION: _call_solver},
    )

    assert not result.is_error, result.output
    assert _urls(result) == ["https://a.example.org/"]
    assert solve.solvers == [_call_solver]
    assert result.metadata["search_engine_captcha"] == {
        "google": {"provider": "recaptcha", "state": "solved", "rounds": 1, "failure": None}
    }
    assert backend.cooldown_remaining("google") == 0


@pytest.mark.parametrize("with_solver", [True, False])
async def test_engine_captcha_that_stays_cools_the_engine_down(
    monkeypatch: pytest.MonkeyPatch, with_solver: bool
) -> None:
    solve = _FakeSolve(solved=False)
    monkeypatch.setattr(browser_search, "solve_captcha", solve)
    manager = _FakeManager(_pages(google=_SORRY))
    backend = _backend(manager, engines=("google",), captcha_cooldown_seconds=600)
    options: dict[str, Any] = {"_browser_profile_owner": OWNER}
    if with_solver:
        options[CAPTCHA_SOLVER_OPTION] = _call_solver

    result = await backend.search("widgets", options=options)

    assert result.is_error
    assert result.metadata["search_engine_failures"] == {"google": "captcha"}
    assert backend.cooldown_remaining("google") > 0
    if with_solver:
        assert result.metadata["search_engine_captcha"] == {
            "google": {
                "provider": "recaptcha",
                "state": "unsolved",
                "rounds": 1,
                "failure": "model_failed",
            }
        }
    else:
        assert solve.solvers == []
        assert "search_engine_captcha" not in result.metadata


async def test_a_solve_that_leaves_the_block_in_place_still_cools_down(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    solve = _FakeSolve(solved=True)
    monkeypatch.setattr(browser_search, "solve_captcha", solve)
    manager = _FakeManager(_pages(google=_SORRY))
    backend = _backend(manager, engines=("google",), captcha_cooldown_seconds=600)

    result = await backend.search(
        "widgets",
        options={"_browser_profile_owner": OWNER, CAPTCHA_SOLVER_OPTION: _call_solver},
    )

    assert result.metadata["search_engine_failures"] == {"google": "captcha"}
    assert backend.cooldown_remaining("google") > 0


async def test_parallel_engines_take_turns_with_the_solver(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    solve = _FakeSolve(solved=False)
    monkeypatch.setattr(browser_search, "solve_captcha", solve)
    manager = _FakeManager(
        _pages(
            google=_SORRY,
            duckduckgo=(
                '<div class="anomaly-modal">bots</div>',
                "https://html.duckduckgo.com/html/",
                200,
            ),
        )
    )
    backend = _backend(manager, engines=("google", "duckduckgo"))

    await backend.search(
        "widgets",
        options={"_browser_profile_owner": OWNER, CAPTCHA_SOLVER_OPTION: _call_solver},
    )

    # The controller answers one request per tool call at a time.
    assert len(solve.solvers) == 2
    assert solve.max_active == 1


async def test_search_queued_behind_a_captcha_does_not_navigate() -> None:
    manager = _FakeManager(
        _pages(google=("<html/>", "https://www.google.com/sorry/index", 429)),
        delays={"google": 0.2},
    )
    backend = _backend(manager, engines=("google",))
    options = {"_browser_profile_owner": OWNER}

    first, second = await asyncio.gather(
        backend.search("one", options=options), backend.search("two", options=options)
    )

    assert first.metadata["search_engine_failures"] == {"google": "captcha"}
    assert second.metadata["search_engine_failures"] == {"google": "cooldown"}
    assert len(manager.navigations) == 1


async def test_consent_follows_the_executor_policy() -> None:
    def consent_page(engine: str, url: str) -> Page:
        return ("<html/>", "https://consent.google.com/ml", 200)

    off = _FakeManager(consent_page)
    off.auto_consent = "off"
    off.consent_buttons = {"Accept all", "Reject all"}
    reject_but_only_accept_offered = _FakeManager(consent_page)
    reject_but_only_accept_offered.auto_consent = "reject"
    reject_but_only_accept_offered.consent_buttons = {"Accept all"}
    opted_out = _FakeManager(consent_page)
    opted_out.auto_consent_disabled_domains = ["google.com"]
    opted_out.consent_buttons = {"Accept all"}

    for manager in (off, reject_but_only_accept_offered, opted_out):
        result = await _backend(manager, engines=("google",)).search("widgets", options={})
        assert result.metadata["search_engine_failures"] == {"google": "consent_failed"}
        assert manager.consent_clicks == []


async def test_full_pool_fails_the_engine_as_pool_busy_without_closing_sessions() -> None:
    manager = _FakeManager(
        _pages(google=(_google_html(["https://a.example.org/"]), "https://www.google.com/", 200))
    )
    manager.max_sessions = 2
    backend = _backend(manager, engines=("google",))
    await backend.search("w", options={"_browser_profile_owner": {"user_email": "a@example.org"}})
    manager.other_slots = 1  # the pool is now full and stays full

    result = await backend.search(
        "w", options={"_browser_profile_owner": {"user_email": "b@example.org"}, "timeout": 0.3}
    )

    assert result.is_error
    assert result.metadata["search_engine_failures"] == {"google": "pool_busy"}
    assert [opened["wait_for_slot"] for opened in manager.opened[1:]] == [False, True]
    assert manager.closed == []  # the first user's warm session is left alone


async def test_engines_waiting_for_a_slot_leave_time_for_a_warm_engine() -> None:
    manager = _FakeManager(
        _pages(
            google=(_google_html(["https://g.example.org/"]), "https://www.google.com/", 200),
            duckduckgo=(_ddg_html(["https://d.example.org/"]), "https://html.duckduckgo.com/", 200),
            startpage=(
                _startpage_html(["https://s.example.org/"]),
                "https://www.startpage.com/do/search",
                200,
            ),
        )
    )
    # The user's Startpage session is already open and fills the pool.
    digest = hashlib.sha256(b"alice@example.org").hexdigest()[:24]
    warm_id = f"web-search-startpage-{digest}"
    manager.sessions[warm_id] = _FakeSession(warm_id, manager, {})
    manager.max_sessions = 1

    result = await _backend(manager).search(
        "widgets", options={"_browser_profile_owner": OWNER, "timeout": 1.0}
    )

    assert not result.is_error
    assert _urls(result) == ["https://s.example.org/"]
    assert result.metadata["search_engine_failures"] == {
        "google": "pool_busy",
        "duckduckgo": "pool_busy",
    }


async def test_page_loads_go_through_the_executor_site_policy() -> None:
    manager = _FakeManager(
        _pages(google=(_google_html(["https://a.example.org/"]), "https://www.google.com/", 200))
    )
    backend = _backend(manager, engines=("google",))

    await backend.search("widgets", options={})
    manager.site_guard.refuse = SitePacingError("site_paced", "paced", site="google.com")
    refused = await backend.search("widgets", options={})

    [(session_id, url)] = manager.site_guard.admitted
    assert session_id == manager.opened[0]["session_id"]
    assert url == manager.navigations[0][1]
    assert refused.metadata["search_engine_failures"] == {"google": "site_paced"}
    assert len(manager.navigations) == 1


def test_rank_fusion_counts_each_engine_once_per_url() -> None:
    def item(engine: str, url: str, rank: int) -> SerpResult:
        return SerpResult(title=url, url=url, snippet="", published=None, engine=engine, rank=rank)

    merged = merge_results(
        [
            (
                "google",
                [
                    item("google", "https://x.example.org/", 1),
                    item("google", "https://x.example.org/?utm_source=a", 2),
                    item("google", "https://y.example.org/", 3),
                ],
            ),
            ("duckduckgo", [item("duckduckgo", "https://y.example.org/", 1)]),
        ],
        limit=5,
    )

    # x has one Google vote (1/61); y has Google rank 3 and DuckDuckGo rank 1.
    assert [entry["url"] for entry in merged] == [
        "https://y.example.org/",
        "https://x.example.org/",
    ]


async def test_consent_opt_out_covers_requested_engine_and_button_frame() -> None:
    def redirected_to_cmp(engine: str, url: str) -> Page:
        return ("<html/>", "https://consent.cmp.example.net/ask", 200)

    # google.com is opted out, but the interstitial is served by a third-party
    # host: only the requested engine URL carries the opt-out.
    requested_opt_out = _FakeManager(redirected_to_cmp)
    requested_opt_out.auto_consent_disabled_domains = ["google.com"]
    requested_opt_out.consent_buttons = {"Accept all"}

    # The dialog sits in a frame of an opted-out consent provider.
    def in_page_dialog(engine: str, url: str) -> Page:
        return ("<html/>", "https://consent.google.com/ml", 200)

    frame_opt_out = _FakeManager(in_page_dialog)
    frame_opt_out.auto_consent_disabled_domains = ["cmp.example.net"]
    frame_opt_out.consent_frames = [("https://cmp.example.net/frame", {"Accept all"})]

    for manager in (requested_opt_out, frame_opt_out):
        result = await _backend(manager, engines=("google",)).search("widgets", options={})
        assert result.metadata["search_engine_failures"] == {"google": "consent_failed"}
        assert manager.consent_clicks == []


async def test_pacing_spaces_page_loads_after_waiting_for_a_slot() -> None:
    manager = _FakeManager(
        _pages(google=(_google_html(["https://a.example.org/"]), "https://www.google.com/", 200))
    )
    manager.max_sessions = 4
    manager.other_slots = 4  # the pool is busy for the first 0.3 s
    backend = _backend(manager, engines=("google",), min_interval_seconds=0.25)

    async def free_pool() -> None:
        await asyncio.sleep(0.3)
        manager.other_slots = 0

    await asyncio.gather(
        free_pool(),
        backend.search("w", options={"_browser_profile_owner": {"user_email": "a@example.org"}}),
        backend.search("w", options={"_browser_profile_owner": {"user_email": "b@example.org"}}),
    )

    first, second = sorted(manager.navigated_at)
    assert second - first >= 0.24


async def test_cooldown_started_while_waiting_for_pacing_skips_the_load() -> None:
    manager = _FakeManager(_pages(google=("<html/>", "https://www.google.com/sorry/index", 429)))
    backend = _backend(manager, engines=("google",), min_interval_seconds=0.2)

    first, second = await asyncio.gather(
        backend.search("w", options={"_browser_profile_owner": {"user_email": "a@example.org"}}),
        backend.search("w", options={"_browser_profile_owner": {"user_email": "b@example.org"}}),
    )

    failures = [first.metadata["search_engine_failures"], second.metadata["search_engine_failures"]]
    assert sorted(item["google"] for item in failures) == ["captcha", "cooldown"]
    assert len(manager.navigations) == 1


async def test_dead_warm_session_is_replaced() -> None:
    manager = _FakeManager(
        _pages(google=(_google_html(["https://a.example.org/"]), "https://www.google.com/", 200))
    )
    backend = _backend(manager, engines=("google",))
    await backend.search("w", options={})
    session_id = manager.opened[0]["session_id"]
    manager.sessions[session_id].page.dead = True

    result = await backend.search("w", options={})

    assert _urls(result) == ["https://a.example.org/"]
    assert manager.closed == [session_id]
    assert len(manager.opened) == 2


async def test_reopen_waits_for_an_unfinished_close_of_the_same_profile() -> None:
    manager = _FakeManager(
        _pages(google=(_google_html(["https://a.example.org/"]), "https://www.google.com/", 200))
    )
    backend = _backend(manager, engines=("google",))
    await backend.search("w", options={})
    manager.sessions[manager.opened[0]["session_id"]].page.dead = True
    manager.close_seconds = 0.5  # longer than the next search's budget

    timed_out = await backend.search("w", options={"timeout": 0.2})
    reopened = await backend.search("w", options={"timeout": 2})

    assert timed_out.metadata["search_engine_failures"] == {"google": "timeout"}
    assert _urls(reopened) == ["https://a.example.org/"]
    assert len(manager.opened) == 2  # no reopen was refused while closing


def _instant_timing(intensity: str = "normal", seed: int = 11) -> tuple[HumanTiming, list[float]]:
    """A seeded timing source whose pauses are recorded instead of slept."""
    slept: list[float] = []

    async def record(seconds: float) -> None:
        slept.append(seconds)

    return HumanTiming(intensity, rng=random.Random(seed), sleep=record), slept


def _google_manager() -> _FakeManager:
    return _FakeManager(
        _pages(google=(_google_html(["https://a.example.org/"]), "https://www.google.com/", 200))
    )


async def test_result_page_gets_a_dwell_and_a_light_scroll_before_it_is_read() -> None:
    manager = _google_manager()
    timing, slept = _instant_timing()

    result = await _backend(manager, engines=("google",), timing=timing).search("w", options={})

    assert _urls(result) == ["https://a.example.org/"]
    assert len(slept) == 1 and 0 < slept[0] <= 2.0  # the dwell before reading
    events = manager.page_events
    assert 2 <= events.count("wheel") <= 4
    assert events.index("read") > max(i for i, event in enumerate(events) if event == "wheel")


async def test_off_timing_reads_the_page_without_dwell_or_scroll() -> None:
    manager = _google_manager()
    timing, slept = _instant_timing("off")

    await _backend(manager, engines=("google",), timing=timing).search("w", options={})

    assert slept == []
    assert manager.page_events == ["read"]


async def test_engine_pacing_never_goes_below_the_configured_minimum() -> None:
    manager = _google_manager()
    timing, _slept = _instant_timing()
    backend = _backend(manager, engines=("google",), min_interval_seconds=0.15, timing=timing)

    for _ in range(4):
        await backend.search("w", options={})

    gaps = [later - earlier for earlier, later in itertools.pairwise(manager.navigated_at)]
    assert min(gaps) >= 0.15
    assert len({round(gap, 3) for gap in gaps}) == len(gaps)  # the gaps vary


async def test_pacing_holds_between_actual_loads_when_waiters_wake_late() -> None:
    manager = _google_manager()
    manager.stall_loop_after_first_load = 0.5  # longer than two pacing gaps
    backend = _backend(manager, engines=("google",), min_interval_seconds=0.15)

    await asyncio.gather(
        *(
            backend.search("w", options={"_browser_profile_owner": {"user_email": email}})
            for email in ("a@example.org", "b@example.org", "c@example.org")
        )
    )

    gaps = [later - earlier for earlier, later in itertools.pairwise(manager.navigated_at)]
    assert len(gaps) == 2
    assert min(gaps) >= 0.15


async def test_captcha_cooldown_and_idle_close_are_jittered_around_their_settings() -> None:
    clock = [1000.0]
    manager = _FakeManager(_pages(google=("<html/>", "https://www.google.com/sorry/index", 429)))
    timing, _slept = _instant_timing()
    backend = _backend(
        manager,
        engines=("google",),
        captcha_cooldown_seconds=100.0,
        session_idle_seconds=900.0,
        timing=timing,
        clock=lambda: clock[0],
    )

    await backend.search("w", options={})

    assert 70.0 <= backend.cooldown_remaining("google") <= 130.0
    assert backend.cooldown_remaining("google") != 100.0
    idle = manager.opened[0]["session_idle_seconds"]
    assert 630.0 <= idle <= 1170.0 and idle != 900.0


async def test_user_session_limit_fails_the_engine_beyond_it() -> None:
    manager = _FakeManager(
        _pages(
            google=(_google_html(["https://g.example.org/"]), "https://www.google.com/", 200),
            duckduckgo=(_ddg_html(["https://d.example.org/"]), "https://html.duckduckgo.com/", 200),
        )
    )
    backend = _backend(manager, engines=("google", "duckduckgo"), max_sessions_per_user=1)
    alice = {"_browser_profile_owner": OWNER}
    bob = {"_browser_profile_owner": {"user_email": "bob@example.org"}}

    first = await backend.search("w", options=alice)
    second = await backend.search("w", options=alice)
    other_user = await backend.search("w", options=bob)

    for result in (first, second, other_user):
        assert list(result.metadata["search_engine_failures"].values()) == ["session_limit"]
    assert len(result.metadata["search_engines_succeeded"]) == 1
    # One session per user; the second search reuses the first one's engine.
    assert len(manager.opened) == 2


def test_factory_reads_the_configured_knobs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(browser_search, "_backend", None)
    monkeypatch.setattr(browser_search, "_backend_key", None)
    manager = BrowserManager(enabled=True)

    def knobs(metadata: dict[str, Any]) -> tuple[Any, ...]:
        backend = get_browser_search_backend({BROWSER_MANAGER_KEY: manager, **metadata})
        assert backend is not None
        return (
            backend.engines,
            backend.parallel,
            backend.max_sessions_per_user,
            backend.session_idle_seconds,
            backend.min_interval_seconds,
            backend.captcha_cooldown_seconds,
            backend.timing.intensity,
        )

    first = get_browser_search_backend({BROWSER_MANAGER_KEY: manager})
    defaults = knobs({})
    configured = knobs(
        {
            "web_browser_search_engines": ["startpage", "google"],
            "web_browser_search_parallel": 1,
            "web_browser_search_max_sessions_per_user": 2,
            "web_browser_search_session_idle_seconds": 1200,
            "web_browser_search_min_interval_seconds": 5,
            "web_browser_search_captcha_cooldown_seconds": 600,
            "web_browser_human_timing": "off",
        }
    )
    unusable = knobs(
        {
            "web_browser_search_engines": "google",
            "web_browser_search_parallel": "many",
            "web_browser_search_max_sessions_per_user": 99,
            "web_browser_search_session_idle_seconds": -5,
            "web_browser_search_min_interval_seconds": float("nan"),
            "web_browser_search_captcha_cooldown_seconds": 10**400,
            "web_browser_human_timing": "frantic",
        }
    )

    # Settings changes reconfigure the same backend, so its cooldowns,
    # pacing and session locks survive them.
    assert get_browser_search_backend({BROWSER_MANAGER_KEY: manager}) is first
    assert defaults == (
        ("google", "duckduckgo", "brave", "startpage"),
        2,
        4,
        900.0,
        3.0,
        1800.0,
        "normal",
    )
    assert configured == (("startpage", "google"), 1, 2, 1200.0, 5.0, 600.0, "off")
    # Unusable values take the default; out-of-range numbers are clamped.
    assert unusable == (
        ("google", "duckduckgo", "brave", "startpage"),
        2,
        4,
        60.0,
        3.0,
        1800.0,
        "normal",
    )
