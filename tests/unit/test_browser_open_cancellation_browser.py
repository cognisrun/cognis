"""Real-browser checks that a cancelled browser open leaves nothing behind."""

from __future__ import annotations

import asyncio
import contextlib
import threading
import time
from collections.abc import AsyncIterator, Callable, Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import psutil
import pytest
import pytest_asyncio
from playwright.async_api import Browser, BrowserContext, BrowserType, async_playwright
from playwright.async_api._context_manager import PlaywrightContextManager

from cognis.tools.executor.browser import manager as manager_module
from cognis.tools.executor.browser.manager import (
    BrowserManager,
    BrowserSession,
    BrowserSessionOwner,
)
from cognis.tools.executor.web.backends import browser as browser_backend
from cognis.tools.executor.web.backends.browser import BrowserFetchBackend

_OWNER = BrowserSessionOwner(execution_scope_id="scope-1", user_email="user@example.com")
_PROFILE_ID = "site-profile"
_PAGE = (
    "<!doctype html><html><head><title>Field notes</title></head><body><main><article>"
    "<h1>Field notes</h1>"
    + "".join(
        f"<p>Paragraph {index} describes the observed sample in plain words, with enough "
        "detail for a reader to follow the method and the result.</p>"
        for index in range(8)
    )
    + "</article></main></body></html>"
).encode()
# Generous upper bound for a cancelled open to finish its teardown.
_SETTLE_SECONDS = 30.0


class _Site:
    """Local site whose /slow page answers only once released."""

    def __init__(self) -> None:
        self.slow_requested = threading.Event()
        self.release = threading.Event()
        site = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: object) -> None:
                return

            def do_GET(self) -> None:
                if self.path == "/slow":
                    site.slow_requested.set()
                    site.release.wait(60)
                try:
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html")
                    self.send_header("Content-Length", str(len(_PAGE)))
                    self.end_headers()
                    self.wfile.write(_PAGE)
                except OSError:
                    return  # The browser that asked is gone.

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"


@pytest.fixture
def site() -> Iterator[_Site]:
    served = _Site()
    thread = threading.Thread(target=served.server.serve_forever, daemon=True)
    thread.start()
    try:
        yield served
    finally:
        served.release.set()
        served.server.shutdown()
        served.server.server_close()


@pytest_asyncio.fixture
async def chromium_available() -> AsyncIterator[None]:
    async with async_playwright() as playwright:
        if not Path(playwright.chromium.executable_path).is_file():
            pytest.skip("Playwright Chromium is not installed")
    yield


@pytest_asyncio.fixture
async def make_manager(
    tmp_path: Path, chromium_available: None
) -> AsyncIterator[Callable[..., BrowserManager]]:
    created: list[BrowserManager] = []

    def make(**overrides: Any) -> BrowserManager:
        options: dict[str, Any] = {
            "runtime": "playwright",
            "channel": None,
            "headed_allowed": True,
            # The bystander plus one more session.
            "max_sessions": 2,
            "profile_base_dir": str(tmp_path / "profiles"),
            "profile_mode_default": "ephemeral",
            "stealth_enabled": False,
            # Installs init scripts on every context, so every open has that stage.
            "fingerprint_hardening": True,
            "auto_consent": "off",
            "network_idle_after_dom_seconds": 0,
        }
        options.update(overrides)
        created.append(BrowserManager(**options))
        return created[-1]

    try:
        yield make
    finally:
        for manager in created:
            await manager.cleanup()


async def _open(
    manager: BrowserManager,
    session_id: str,
    url: str,
    *,
    persistent: bool = False,
    headless: bool = True,
    **options: Any,
) -> BrowserSession:
    return await manager.open_session(
        session_id=session_id,
        url=url,
        headless=headless,
        profile_mode="persistent_local" if persistent else "ephemeral",
        profile_id=_PROFILE_ID if persistent else None,
        owner=_OWNER,
        **options,
    )


class _Hook:
    """Marks the moment a hooked Playwright call is ready to be cancelled."""

    def __init__(self) -> None:
        self.ready = asyncio.Event()
        self.returned = asyncio.Event()


def _hook(
    monkeypatch: pytest.MonkeyPatch, owner: type, name: str, *, creates: bool = False
) -> _Hook:
    """Hook ``owner.name`` so a test can cancel its caller while it runs.

    A call that only acts on an object the caller holds is ready as soon as it
    starts. A call that creates a Chrome object is ready once Chrome created
    it; its answer then reaches the caller a moment later, as from a busy
    Chrome, so the cancellation lands while the caller has no handle yet.
    """
    hook = _Hook()
    original = getattr(owner, name)

    async def hooked(self: Any, *args: Any, **kwargs: Any) -> Any:
        try:
            if not creates:
                hook.ready.set()
                return await original(self, *args, **kwargs)
            created = await original(self, *args, **kwargs)
            hook.ready.set()
            await asyncio.sleep(0.5)
            return created
        finally:
            hook.returned.set()

    monkeypatch.setattr(owner, name, hooked)
    return hook


async def _cancel_when_ready(task: asyncio.Task[Any], hook: _Hook) -> None:
    async with asyncio.timeout(_SETTLE_SECONDS):
        await hook.ready.wait()
    assert not hook.returned.is_set()
    await _cancel(task)


async def _cancel(task: asyncio.Task[Any]) -> None:
    """Cancel an open and wait until its cancellation propagated."""
    task.cancel()
    await asyncio.wait({task}, timeout=_SETTLE_SECONDS)
    assert task.done(), "the cancelled open did not finish"
    assert task.cancelled()


def _descendants(matches: Callable[[list[str]], bool]) -> list[psutil.Process]:
    found = []
    for process in psutil.Process().children(recursive=True):
        try:
            if matches(process.cmdline()):
                found.append(process)
        except psutil.Error:
            continue
    return found


def _browser_processes(user_data_dir: Path | None = None) -> list[psutil.Process]:
    """Chrome browser processes started by this test, optionally for one profile."""

    def matches(args: list[str]) -> bool:
        data_dirs = [arg.split("=", 1)[1] for arg in args if arg.startswith("--user-data-dir=")]
        if not data_dirs or any(arg.startswith("--type=") for arg in args):
            return False
        return user_data_dir is None or data_dirs[0] == str(user_data_dir)

    return _descendants(matches)


def _driver_processes() -> list[psutil.Process]:
    return _descendants(lambda args: "run-driver" in args)


def _xvfb_processes() -> list[psutil.Process]:
    return _descendants(lambda args: bool(args) and Path(args[0]).name == "Xvfb")


def _kill(processes: list[psutil.Process]) -> None:
    """Kill what a failed check left running; Xvfb outlives the test process."""
    for process in processes:
        with contextlib.suppress(psutil.NoSuchProcess):
            process.kill()


async def _chrome_context_count(browser: Browser) -> int:
    """Count the contexts Chrome holds, including any Playwright never handed out."""
    cdp = await browser.new_browser_cdp_session()
    try:
        contexts = await cdp.send("Target.getBrowserContexts")
    finally:
        await cdp.detach()
    return len(contexts["browserContextIds"])


async def _still_running(processes: list[psutil.Process]) -> list[psutil.Process]:
    """Return the processes still running after a short grace period to exit."""

    def running() -> list[psutil.Process]:
        alive = []
        for process in processes:
            try:
                if process.status() != psutil.STATUS_ZOMBIE:
                    alive.append(process)
            except psutil.NoSuchProcess:
                continue
        return alive

    deadline = time.monotonic() + 5
    while (alive := running()) and time.monotonic() < deadline:
        await asyncio.sleep(0.1)
    return alive


async def _assert_open_left_nothing(
    manager: BrowserManager,
    site: _Site,
    *,
    bystander: BrowserSession | None,
    persistent: bool,
) -> None:
    """The cancelled open left no session, context, Chrome, profile lock or slot."""
    listed = await manager.list_sessions(owner=_OWNER)
    assert [item["session_id"] for item in listed] == (
        [bystander.session_id] if bystander is not None else []
    )
    if bystander is not None and bystander.profile_mode == "ephemeral":
        # Only the bystander's context is left in the shared browser.
        assert await _chrome_context_count(bystander.context.browser) == 1
    profile = manager.profile_base_dir / _PROFILE_ID
    if persistent:
        assert await _still_running(_browser_processes(profile)) == []
        assert not (profile / "SingletonLock").is_symlink()
    # With max_sessions=2 next to the bystander this opens only when the
    # cancelled open's slot is free again.
    reopened = await _open(
        manager, "reopened", f"{site.base}/page", persistent=persistent, wait_for_slot=False
    )
    assert reopened.navigation_status == 200
    if persistent:
        # No Chrome from the cancelled open showed up late on the profile.
        assert len(_browser_processes(profile)) == 1


_STAGES: dict[str, tuple[type, str, bool]] = {
    "persistent_launch": (BrowserType, "launch_persistent_context", True),
    "context_creation": (Browser, "new_context", True),
    "init_scripts": (BrowserContext, "add_init_script", False),
    "route_install": (BrowserContext, "route", False),
}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("stage", "persistent"),
    [
        ("persistent_launch", True),
        ("context_creation", False),
        ("init_scripts", True),
        ("init_scripts", False),
        ("route_install", True),
        ("route_install", False),
    ],
)
async def test_open_cancelled_while_building_the_session_leaves_nothing_behind(
    stage: str,
    persistent: bool,
    make_manager: Callable[..., BrowserManager],
    site: _Site,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pacing = {"sites": {"127.0.0.1": {"min_action_interval_seconds": 0}}}
    manager = make_manager(site_pacing=pacing if stage == "route_install" else None)
    # Keeps the headless runtime up, so a stray context or Chrome is not
    # cleaned up by the runtime stopping.
    bystander = await _open(manager, "bystander", "about:blank")
    owner, name, creates = _STAGES[stage]
    hook = _hook(monkeypatch, owner, name, creates=creates)

    probe = asyncio.create_task(_open(manager, "probe", f"{site.base}/page", persistent=persistent))
    await _cancel_when_ready(probe, hook)

    await _assert_open_left_nothing(manager, site, bystander=bystander, persistent=persistent)


@pytest.mark.asyncio
@pytest.mark.parametrize(("persistent", "headless"), [(False, True), (True, True), (True, False)])
async def test_open_cancelled_during_first_navigation_closes_the_session(
    persistent: bool,
    headless: bool,
    make_manager: Callable[..., BrowserManager],
    site: _Site,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DISPLAY", raising=False)
    manager = make_manager()
    bystander = await _open(manager, "bystander", "about:blank") if headless else None

    probe = asyncio.create_task(
        _open(manager, "probe", f"{site.base}/slow", persistent=persistent, headless=headless)
    )
    assert await asyncio.to_thread(site.slow_requested.wait, _SETTLE_SECONDS)
    xvfb = _xvfb_processes()
    try:
        assert bool(xvfb) is not headless
        await _cancel(probe)
        # The headed session was the only one on the virtual display.
        assert await _still_running(xvfb) == []
    finally:
        _kill(xvfb)
    site.release.set()

    await _assert_open_left_nothing(manager, site, bystander=bystander, persistent=persistent)


@pytest.mark.asyncio
async def test_open_cancelled_while_the_shared_browser_launches_closes_it(
    make_manager: Callable[..., BrowserManager],
    site: _Site,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = make_manager()
    # A persistent session keeps the headless runtime up without starting the
    # shared browser that ephemeral sessions use.
    bystander = await _open(manager, "bystander", "about:blank", persistent=True)
    bystander_chrome = {process.pid for process in _browser_processes()}
    hook = _hook(monkeypatch, BrowserType, "launch", creates=True)

    probe = asyncio.create_task(_open(manager, "probe", f"{site.base}/page"))
    await _cancel_when_ready(probe, hook)

    others = [p for p in _browser_processes() if p.pid not in bystander_chrome]
    assert await _still_running(others) == []
    await _assert_open_left_nothing(manager, site, bystander=bystander, persistent=False)
    # The bystander's Chrome and the one shared browser the reopen launched.
    assert len(_browser_processes()) == 2


@pytest.mark.asyncio
async def test_open_cancelled_while_playwright_starts_stops_its_driver(
    make_manager: Callable[..., BrowserManager],
    site: _Site,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = make_manager()
    earlier = {process.pid for process in _driver_processes()}
    hook = _hook(monkeypatch, PlaywrightContextManager, "start", creates=True)

    probe = asyncio.create_task(_open(manager, "probe", f"{site.base}/page"))
    async with asyncio.timeout(_SETTLE_SECONDS):
        await hook.ready.wait()
    driver = [p for p in _driver_processes() if p.pid not in earlier]
    assert len(driver) == 1
    await _cancel_when_ready(probe, hook)

    assert await _still_running(driver) == []
    await _assert_open_left_nothing(manager, site, bystander=None, persistent=False)


@pytest.mark.asyncio
async def test_open_cancelled_while_xvfb_starts_stops_xvfb(
    make_manager: Callable[..., BrowserManager],
    site: _Site,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("DISPLAY", raising=False)
    manager = make_manager()
    waiting = asyncio.Event()

    async def _never_ready(**_: object) -> None:
        waiting.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(manager, "_wait_for_virtual_display_ready", _never_ready)

    probe = asyncio.create_task(_open(manager, "probe", f"{site.base}/page", headless=False))
    async with asyncio.timeout(_SETTLE_SECONDS):
        await waiting.wait()
    xvfb = _xvfb_processes()
    try:
        assert len(xvfb) == 1
        await _cancel(probe)
        assert await _still_running(xvfb) == []
    finally:
        _kill(xvfb)

    await _assert_open_left_nothing(manager, site, bystander=None, persistent=False)


@pytest.mark.asyncio
async def test_repeated_cancellation_does_not_cut_the_teardown_short(
    make_manager: Callable[..., BrowserManager],
    site: _Site,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = make_manager()
    bystander = await _open(manager, "bystander", "about:blank")
    close_started = asyncio.Event()
    closed = asyncio.Event()
    original_close = BrowserContext.close

    async def slow_close(self: BrowserContext, *args: Any, **kwargs: Any) -> None:
        if self is bystander.context:
            return await original_close(self, *args, **kwargs)
        close_started.set()
        await asyncio.sleep(0.5)
        await original_close(self, *args, **kwargs)
        closed.set()

    monkeypatch.setattr(BrowserContext, "close", slow_close)

    probe = asyncio.create_task(_open(manager, "probe", f"{site.base}/slow"))
    assert await asyncio.to_thread(site.slow_requested.wait, _SETTLE_SECONDS)
    probe.cancel()
    async with asyncio.timeout(10):
        await close_started.wait()
    for _ in range(3):
        probe.cancel()
        await asyncio.sleep(0.05)
    await asyncio.wait({probe}, timeout=_SETTLE_SECONDS)

    assert probe.cancelled()
    # The cancellation propagated only after the context was closed.
    assert closed.is_set()
    site.release.set()
    await _assert_open_left_nothing(manager, site, bystander=bystander, persistent=False)


@pytest.mark.asyncio
async def test_cancelled_open_stops_waiting_for_a_stuck_close_at_the_bound(
    make_manager: Callable[..., BrowserManager],
    site: _Site,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(manager_module, "_OPEN_TEARDOWN_SECONDS", 1.0, raising=False)
    manager = make_manager()
    gate = asyncio.Event()
    close_started = asyncio.Event()
    original_close = BrowserContext.close

    async def stuck_close(self: BrowserContext, *args: Any, **kwargs: Any) -> None:
        close_started.set()
        await gate.wait()
        await original_close(self, *args, **kwargs)

    monkeypatch.setattr(BrowserContext, "close", stuck_close)
    loop = asyncio.get_running_loop()

    probe = asyncio.create_task(_open(manager, "probe", f"{site.base}/slow"))
    assert await asyncio.to_thread(site.slow_requested.wait, _SETTLE_SECONDS)
    cancelled_at = loop.time()
    probe.cancel()
    async with asyncio.timeout(10):
        await close_started.wait()
    # A wait whose deadline restarts on every cancellation would end only
    # one bound after the last of these.
    for _ in range(3):
        await asyncio.sleep(0.3)
        probe.cancel()
    await asyncio.wait({probe}, timeout=_SETTLE_SECONDS)
    elapsed = loop.time() - cancelled_at

    assert probe.cancelled()
    assert 0.95 <= elapsed < 1.6
    # The close goes on under the manager; the session stays visible and counted.
    listed = await manager.list_sessions(owner=_OWNER)
    assert [(item["session_id"], item["state"]) for item in listed] == [
        ("probe", "terminal_cleanup_pending")
    ]
    gate.set()
    async with asyncio.timeout(_SETTLE_SECONDS):
        while await manager.list_sessions(owner=_OWNER):
            await asyncio.sleep(0.05)
    site.release.set()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("reopened_id", "max_sessions"),
    [
        ("second", 2),
        # Browser search reopens an engine's session under the same ID.
        ("first", 2),
        # The closing session holds the only slot.
        ("second", 1),
    ],
)
async def test_reopen_waits_for_the_idle_close_of_its_profile(
    reopened_id: str,
    max_sessions: int,
    make_manager: Callable[..., BrowserManager],
    site: _Site,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Headed Chrome takes the profile's singleton lock; the headless shell does not.
    monkeypatch.delenv("DISPLAY", raising=False)
    manager = make_manager(max_sessions=max_sessions)
    first = await _open(manager, "first", f"{site.base}/page", persistent=True, headless=False)
    close_started = asyncio.Event()
    original_close = BrowserContext.close

    async def slow_close(self: BrowserContext, *args: Any, **kwargs: Any) -> None:
        close_started.set()
        # Chrome keeps the profile locked until it has exited.
        await asyncio.sleep(2)
        await original_close(self, *args, **kwargs)

    monkeypatch.setattr(BrowserContext, "close", slow_close)
    first.last_used_at = datetime.now(UTC) - timedelta(hours=1)
    # Listing sessions reaps idle ones, like the idle reaper does.
    reaping = asyncio.create_task(manager.list_sessions(owner=_OWNER))
    async with asyncio.timeout(10):
        await close_started.wait()

    second = await _open(manager, reopened_id, f"{site.base}/page", persistent=True, headless=False)

    assert second.navigation_status == 200
    await reaping
    listed = await manager.list_sessions(owner=_OWNER)
    assert [item["session_id"] for item in listed] == [reopened_id]


@pytest.mark.asyncio
async def test_slow_startup_does_not_count_as_idle_time(
    make_manager: Callable[..., BrowserManager],
    site: _Site,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = make_manager()
    original_new_context = Browser.new_context

    async def slow_new_context(self: Browser, *args: Any, **kwargs: Any) -> BrowserContext:
        await asyncio.sleep(1.5)
        return await original_new_context(self, *args, **kwargs)

    monkeypatch.setattr(Browser, "new_context", slow_new_context)

    probe = asyncio.create_task(
        _open(manager, "probe", f"{site.base}/slow", session_idle_seconds=1)
    )
    assert await asyncio.to_thread(site.slow_requested.wait, _SETTLE_SECONDS)
    # Listing sessions reaps idle ones, like the idle reaper does.
    listed = await manager.list_sessions(owner=_OWNER)
    site.release.set()

    assert [(item["session_id"], item["state"]) for item in listed] == [("probe", "active")]
    assert (await probe).navigation_status == 200


@pytest.mark.asyncio
async def test_context_created_after_the_close_bound_is_closed_and_released(
    make_manager: Callable[..., BrowserManager],
    site: _Site,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(manager_module, "_OPEN_TEARDOWN_SECONDS", 0.5, raising=False)
    monkeypatch.setattr(manager_module, "_CONTEXT_CLOSE_SECONDS", 0.5, raising=False)
    manager = make_manager()
    bystander = await _open(manager, "bystander", "about:blank")
    ready = asyncio.Event()
    original_new_context = Browser.new_context

    async def late_new_context(self: Browser, *args: Any, **kwargs: Any) -> BrowserContext:
        created = await original_new_context(self, *args, **kwargs)
        ready.set()
        # Chrome answers long after one close attempt would have given up.
        await asyncio.sleep(2)
        return created

    monkeypatch.setattr(Browser, "new_context", late_new_context)

    probe = asyncio.create_task(_open(manager, "probe", f"{site.base}/page"))
    async with asyncio.timeout(_SETTLE_SECONDS):
        await ready.wait()
    await _cancel(probe)
    # The close goes on under the manager until Chrome answered.
    async with asyncio.timeout(_SETTLE_SECONDS):
        while [item["session_id"] for item in await manager.list_sessions(owner=_OWNER)] != [
            "bystander"
        ]:
            await asyncio.sleep(0.1)

    await _assert_open_left_nothing(manager, site, bystander=bystander, persistent=False)


@pytest.mark.asyncio
async def test_browser_fetch_timeout_releases_the_profile_for_the_next_fetch(
    make_manager: Callable[..., BrowserManager],
    site: _Site,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # web_fetch upgrades every URL to HTTPS; the local test server speaks HTTP.
    monkeypatch.setattr(browser_backend, "sanitise_url", lambda url: url)
    manager = make_manager()
    backend = BrowserFetchBackend(manager, network_idle_after_dom_seconds=0)

    timed_out = await backend.fetch(f"{site.base}/slow", timeout=2)
    assert timed_out.is_error is True
    assert timed_out.metadata["browser_failure_category"] == "browser_timeout"
    site.release.set()
    fetched = await backend.fetch(f"{site.base}/page", timeout=30)

    assert fetched.is_error is False, fetched.output
    assert "Paragraph 3" in fetched.output
