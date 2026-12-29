"""What a page's own scripts can see of the executor browser (real Chromium)."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from patchright.async_api import Error as PatchrightError
from patchright.async_api import async_playwright as patchright_playwright
from playwright.async_api import async_playwright

from cognis.tools.executor.browser.manager import BrowserManager, BrowserSessionOwner

_VIEWPORT = (1280, 800)

# The page reports from its own main-world scripts once its consent dialog was
# accepted; Patchright's ``evaluate`` runs in an isolated world and would not see
# what a site sees.
_PAGE = b"""<!doctype html>
<meta charset="utf-8">
<script>
  const attachShadowAtStart = String(Element.prototype.attachShadow);
  const debugLines = [];
  console.debug = (...args) => debugLines.push(args.join(" "));
</script>
<div id="onetrust-banner-sdk" style="position:fixed;bottom:0;left:0;right:0">
  We use cookies.
  <button id="onetrust-accept-btn-handler">Accept all</button>
</div>
<pre id="report"></pre>
<script>
  function report() {
    const node = document.getElementById("report");
    node.textContent = JSON.stringify({
      globals: Object.getOwnPropertyNames(window).filter((name) => /cognis/i.test(name)),
      debugLines: debugLines.filter((line) => /cognis/i.test(line)),
      attachShadow: attachShadowAtStart,
      getBattery: String(navigator.getBattery),
      getChannelData: String(AudioBuffer.prototype.getChannelData),
      inner: [innerWidth, innerHeight],
      screen: [screen.width, screen.height],
    });
    node.dataset.ready = "1";
  }
  document.getElementById("onetrust-accept-btn-handler").onclick = () => setTimeout(report, 100);
</script>
"""


class _Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(_PAGE)))
        self.end_headers()
        self.wfile.write(_PAGE)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


@pytest.fixture
def page_url() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/"
    finally:
        server.shutdown()
        server.server_close()


async def _require_chrome() -> None:
    try:
        async with patchright_playwright() as playwright:
            browser = await playwright.chromium.launch(channel="chrome", headless=True)
            await browser.close()
    except PatchrightError as exc:
        if "is not found" not in exc.message:
            raise
        pytest.skip(f"Google Chrome is not installed: {exc.message}")


async def _require_chromium() -> None:
    async with async_playwright() as playwright:
        if not Path(playwright.chromium.executable_path).is_file():
            pytest.skip("Playwright Chromium is not installed")


async def _page_report(
    tmp_path: Path, url: str, *, profile_mode: str, **manager_options: Any
) -> dict[str, Any]:
    manager = BrowserManager(
        profile_base_dir=str(tmp_path / "profiles"),
        viewport_width=_VIEWPORT[0],
        viewport_height=_VIEWPORT[1],
        auto_consent="accept",
        auto_consent_delay_ms=100,
        **manager_options,
    )
    try:
        session = await manager.open_session(
            session_id="page-view",
            url=url,
            headless=True,
            profile_mode=profile_mode,
            owner=BrowserSessionOwner(execution_scope_id="scope", user_email="alice@example.com"),
        )
        report = session.page.locator("#report[data-ready]")
        await report.wait_for(state="attached", timeout=15_000)
        assert session.browser_settings is not None
        return {
            **json.loads(await report.text_content() or ""),
            "settings": session.browser_settings.as_dict(),
        }
    finally:
        await manager.cleanup()


@pytest.mark.asyncio
@pytest.mark.parametrize("profile_mode", ["persistent_local", "ephemeral"])
async def test_patchright_page_sees_no_override_even_when_hardening_is_requested(
    tmp_path: Path, page_url: str, profile_mode: str
) -> None:
    await _require_chrome()

    seen = await _page_report(
        tmp_path,
        page_url,
        profile_mode=profile_mode,
        runtime="patchright",
        channel="chrome",
        fingerprint_hardening=True,
    )

    assert seen["globals"] == []
    assert seen["debugLines"] == []
    assert "[native code]" in seen["attachShadow"]
    assert "[native code]" in seen["getBattery"]
    assert "[native code]" in seen["getChannelData"]
    assert seen["inner"] == list(_VIEWPORT)
    assert seen["inner"][0] <= seen["screen"][0]
    assert seen["inner"][1] <= seen["screen"][1]
    assert seen["settings"]["fingerprint_hardening"] is False


@pytest.mark.asyncio
async def test_playwright_auto_consent_leaves_nothing_named_after_cognis(
    tmp_path: Path, page_url: str
) -> None:
    await _require_chromium()

    seen = await _page_report(
        tmp_path,
        page_url,
        profile_mode="ephemeral",
        runtime="playwright",
        channel=None,
        fingerprint_hardening=False,
    )

    assert seen["globals"] == []
    assert seen["debugLines"] == []
