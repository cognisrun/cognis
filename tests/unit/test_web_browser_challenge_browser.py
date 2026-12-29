"""Real-browser checks for browser web_fetch challenge handling and captcha detection."""

from __future__ import annotations

import asyncio
import json
import threading
from collections import Counter
from collections.abc import AsyncIterator, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import pytest_asyncio
from patchright.async_api import Error as PatchrightError
from patchright.async_api import async_playwright as patchright_playwright
from playwright.async_api import async_playwright

from cognis.tools.executor.browser import captcha as captcha_module
from cognis.tools.executor.browser import challenge
from cognis.tools.executor.browser.manager import BrowserManager
from cognis.tools.executor.web.backends import browser as browser_backend
from cognis.tools.executor.web.backends.browser import BrowserFetchBackend

_ARTICLE = (
    "<!doctype html><html><head><title>Field notes</title></head><body><main><article>"
    "<h1>Field notes</h1>"
    + "".join(
        f"<p>Paragraph {index} describes the observed sample in plain words, with enough "
        "detail for a reader to follow the method, the result and the remaining doubts.</p>"
        for index in range(12)
    )
    + "</article></main></body></html>"
).encode()

_SELF_CLEARING_CHALLENGE = b"""<!doctype html><title>Just a moment...</title>
<p>Checking your browser.</p>
<script>setTimeout(() => location.replace('/article'), 2000);</script>"""

_FAST_CLEARING_CHALLENGE = b"""<!doctype html><title>Just a moment...</title>
<p>Checking your browser.</p>
<script>setTimeout(() => location.replace('/article'), 100);</script>"""

_STUCK_CHALLENGE = b"""<!doctype html><title>Just a moment...</title>
<p>Checking your browser before accessing the site.</p>"""


_FRAME_STYLE = "width:300px;height:65px;border:0"
# A thick frame border offsets the frame's content from its box.
_BORDERED_FRAME_STYLE = "width:300px;height:220px;border:40px solid #ddd"
_FRAME_STYLES = {
    "/checkbox-bordered": _BORDERED_FRAME_STYLE,
    "/checkbox-translated": f"{_FRAME_STYLE};transform:translate(30px,10px)",
    # Mirrored: the checkbox keeps its size, but page offsets flip in the frame.
    "/checkbox-mirrored": f"{_FRAME_STYLE};transform:scaleX(-1)",
}


def _checkbox_challenge(
    frame_origin: str,
    *,
    covered: bool = False,
    widget: str = "/widget",
    shadow: bool = False,
    frame_style: str = _FRAME_STYLE,
) -> bytes:
    # A transparent layer over the widget stands in for an overlay that would
    # receive the click instead of the checkbox.
    cover = '<div style="position:fixed;inset:0;z-index:10"></div>' if covered else ""
    frame = f'<iframe src="{frame_origin}{widget}" style="{frame_style}"></iframe>{cover}'
    if shadow:
        # Like Cloudflare's challenge page: the widget frame (and here the
        # cover) live in a closed shadow root.
        frame = (
            '<div id="host"></div><script>document.getElementById("host")'
            f".attachShadow({{mode: 'closed'}}).innerHTML = {json.dumps(frame)};</script>"
        )
    return f"""<!doctype html><title>Just a moment...</title>
<p>Verify you are human by completing the action below.</p>
{frame}
<script>
  window.addEventListener('message', (event) => {{
    if (event.data === 'verified') location.replace('/article');
  }});
</script>""".encode()


_WIDGET = b"""<!doctype html><body style="margin:0">
<label style="display:block;padding:20px"><input type="checkbox" id="box"
  onclick="parent.postMessage('verified', '*')"> Verify you are human</label></body>"""

# Turnstile's widget document keeps its checkbox in a closed shadow root too.
_SHADOW_WIDGET = b"""<!doctype html><body style="margin:0"><div id="host"></div><script>
  const root = document.getElementById('host').attachShadow({mode: 'closed'});
  root.innerHTML = '<label style="display:block;padding:20px">'
    + '<input type="checkbox" id="box"> Verify you are human</label>';
  root.getElementById('box').addEventListener('click', () => parent.postMessage('verified', '*'));
</script></body>"""


def _slotted_challenge(frame_origin: str, wrapper_style: str) -> bytes:
    # The widget frame is slotted into a shadow tree that wraps it in a styled
    # element; that wrapper is not among the frame's DOM ancestors.
    shadow = f'<div style="{wrapper_style}"><slot></slot></div>'
    return f"""<!doctype html><title>Just a moment...</title>
<p>Verify you are human by completing the action below.</p>
<div id="host"><iframe src="{frame_origin}/widget" style="{_FRAME_STYLE}"></iframe></div>
<script>
  document.getElementById('host').attachShadow({{mode: 'open'}}).innerHTML = {json.dumps(shadow)};
  window.addEventListener('message', (event) => {{
    if (event.data === 'verified') location.replace('/article');
  }});
</script>""".encode()


_SLOT_WRAPPER_STYLES = {
    "/checkbox-slotted": "padding:10px",
    "/checkbox-slotted-mirrored": "transform:scaleX(-1)",
    "/checkbox-slotted-3d": "transform:perspective(300px) rotateY(25deg)",
}


# A transparent button over the checkbox and a tall label around it: a press at
# the checkbox lands on the button, a little below and right of it on the label.
_CENTER_BUTTON_WIDGET = b"""<!doctype html><body style="margin:0">
<label style="display:block;padding:20px;height:150px"><input type="checkbox" id="box"
  onclick="parent.postMessage('verified', '*')"> Verify you are human</label>
<button style="position:absolute;left:0;top:0;width:60px;height:60px;opacity:0">Help</button>
</body>"""


def _label_button_widget(mode: str) -> bytes:
    # A button in a shadow root inside the label covers the checkbox.
    return f"""<!doctype html><body style="margin:0">
<label style="display:block;padding:20px;position:relative"><input type="checkbox" id="box"
  onclick="parent.postMessage('verified', '*')"> Verify you are human
<span id="cover" style="position:absolute;inset:0"></span></label><script>
  document.getElementById('cover').attachShadow({{mode: '{mode}'}}).innerHTML =
    '<button style="width:100%;height:100%;opacity:0">Help</button>';
</script></body>""".encode()


def _article_with_captcha_form(frame_origin: str) -> bytes:
    menu = "".join(f'<a href="/s/{index}">Menu entry {index}</a>' for index in range(200))
    article = _ARTICLE.decode().replace(
        "</article>",
        "".join(
            f"<p>Follow-up note {index} records how the sample changed over the next week.</p>"
            for index in range(30)
        )
        + f'</article><form><textarea></textarea><iframe src="{frame_origin}'
        '/recaptcha/api2/anchor?k=site-key" style="width:304px;height:78px;border:0">'
        "</iframe></form>",
    )
    # A collapsed mobile menu: long, but not rendered.
    return article.replace("<body>", f'<body><nav style="display:none">{menu}</nav>').encode()


_INNER_COVER = b'<div style="position:fixed;inset:0;z-index:10"></div>'


def _captcha_page(frame_origin: str) -> bytes:
    return f"""<!doctype html><title>Please verify</title>
<p>Prove your humanity to continue.</p>
<iframe src="{frame_origin}/recaptcha/api2/anchor?k=site-key"
  style="width:304px;height:78px;border:0"></iframe>
<textarea name="g-recaptcha-response" style="display:none"></textarea>
<div hidden>{"Hidden template text for the page shown after verification. " * 60}</div>
<footer>{"Visible site footer link with a long descriptive label. " * 60}</footer>""".encode()


class _Site:
    def __init__(self) -> None:
        self.hits: Counter[str] = Counter()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{port}"
        # Another origin on the same server, for cross-origin widget frames.
        self.frame_origin = f"http://localhost:{port}"

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        site = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: object) -> None:
                return

            def do_GET(self) -> None:
                path = self.path.split("?", 1)[0]
                site.hits[path] += 1
                challenge_headers = {"cf-mitigated": "challenge"}
                if path == "/self-clearing":
                    self._send(403, _SELF_CLEARING_CHALLENGE, challenge_headers)
                elif path == "/fast-clearing":
                    self._send(403, _FAST_CLEARING_CHALLENGE, challenge_headers)
                elif path == "/stuck":
                    self._send(200, _STUCK_CHALLENGE, challenge_headers)
                elif path == "/stuck-403":
                    self._send(403, _STUCK_CHALLENGE, challenge_headers)
                elif path == "/checkbox":
                    self._send(403, _checkbox_challenge(site.frame_origin), challenge_headers)
                elif path == "/checkbox-headerless":
                    self._send(200, _checkbox_challenge(site.frame_origin))
                elif path == "/checkbox-covered":
                    self._send(
                        403,
                        _checkbox_challenge(site.frame_origin, covered=True),
                        challenge_headers,
                    )
                elif path == "/checkbox-in-shadow":
                    self._send(
                        403,
                        _checkbox_challenge(site.frame_origin, shadow=True),
                        challenge_headers,
                    )
                elif path == "/checkbox-shadow-covered":
                    self._send(
                        403,
                        _checkbox_challenge(site.frame_origin, shadow=True, covered=True),
                        challenge_headers,
                    )
                elif path == "/turnstile-shadow":
                    self._send(
                        403,
                        _checkbox_challenge(
                            site.frame_origin, shadow=True, widget="/widget-in-shadow"
                        ),
                        challenge_headers,
                    )
                elif path in _SLOT_WRAPPER_STYLES:
                    self._send(
                        403,
                        _slotted_challenge(site.frame_origin, _SLOT_WRAPPER_STYLES[path]),
                        challenge_headers,
                    )
                elif path in _FRAME_STYLES:
                    self._send(
                        403,
                        _checkbox_challenge(site.frame_origin, frame_style=_FRAME_STYLES[path]),
                        challenge_headers,
                    )
                elif path == "/checkbox-bordered-button":
                    self._send(
                        403,
                        _checkbox_challenge(
                            site.frame_origin,
                            widget="/widget-center-button",
                            frame_style=_BORDERED_FRAME_STYLE,
                        ),
                        challenge_headers,
                    )
                elif path == "/widget-center-button":
                    self._send(200, _CENTER_BUTTON_WIDGET)
                elif path == "/widget":
                    self._send(200, _WIDGET)
                elif path == "/widget-in-shadow":
                    self._send(200, _SHADOW_WIDGET)
                elif path in ("/checkbox-label-open-button", "/checkbox-label-closed-button"):
                    widget = path.replace("/checkbox-", "/widget-")
                    self._send(
                        403,
                        _checkbox_challenge(site.frame_origin, widget=widget),
                        challenge_headers,
                    )
                elif path == "/widget-label-open-button":
                    self._send(200, _label_button_widget("open"))
                elif path == "/widget-label-closed-button":
                    self._send(200, _label_button_widget("closed"))
                elif path == "/widget-covered":
                    self._send(200, _WIDGET + _INNER_COVER)
                elif path == "/checkbox-frame-covered":
                    self._send(
                        403,
                        _checkbox_challenge(site.frame_origin, widget="/widget-covered"),
                        challenge_headers,
                    )
                elif path == "/captcha":
                    self._send(200, _captcha_page(site.frame_origin))
                elif path == "/article-with-captcha-form":
                    self._send(200, _article_with_captcha_form(site.frame_origin))
                elif path == "/recaptcha/api2/anchor":
                    self._send(200, b"<!doctype html><body>captcha widget</body>")
                elif path == "/article":
                    self._send(200, _ARTICLE)
                else:
                    self._send(404, b"missing")

            def _send(
                self, status: int, body: bytes, headers: dict[str, str] | None = None
            ) -> None:
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                for key, value in (headers or {}).items():
                    self.send_header(key, value)
                self.end_headers()
                self.wfile.write(body)

        return Handler


@pytest.fixture
def site() -> Iterator[_Site]:
    served = _Site()
    thread = threading.Thread(target=served.server.serve_forever, daemon=True)
    thread.start()
    try:
        yield served
    finally:
        served.server.shutdown()
        served.server.server_close()


@pytest_asyncio.fixture
async def chromium_available() -> AsyncIterator[None]:
    async with async_playwright() as playwright:
        if not Path(playwright.chromium.executable_path).is_file():
            pytest.skip("Playwright Chromium is not installed")
    yield


@pytest_asyncio.fixture
async def manager(tmp_path: Path) -> AsyncIterator[BrowserManager]:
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


@pytest_asyncio.fixture
async def chrome_manager(tmp_path: Path) -> AsyncIterator[BrowserManager]:
    """Patchright with Google Chrome, the executor's default browser runtime."""
    try:
        async with patchright_playwright() as playwright:
            browser = await playwright.chromium.launch(channel="chrome", headless=True)
            await browser.close()
    except PatchrightError as exc:
        if "is not found" not in exc.message:
            raise
        pytest.skip(f"Google Chrome is not installed: {exc.message}")
    browser_manager = BrowserManager(
        runtime="patchright",
        channel="chrome",
        profile_base_dir=str(tmp_path / "profiles"),
        stealth_enabled=False,
        auto_consent="off",
        network_idle_after_dom_seconds=1,
    )
    try:
        yield browser_manager
    finally:
        await browser_manager.cleanup()


@pytest.fixture(autouse=True)
def _plain_http(monkeypatch: pytest.MonkeyPatch) -> None:
    # web_fetch upgrades every URL to HTTPS; the local test server speaks HTTP.
    monkeypatch.setattr(browser_backend, "sanitise_url", lambda url: url)


@pytest.mark.asyncio
@pytest.mark.usefixtures("chromium_available")
async def test_navigation_status_follows_a_self_navigating_challenge(
    manager: BrowserManager, site: _Site
) -> None:
    session = await manager.open_session(
        session_id="s1", url=f"{site.base}/self-clearing", profile_mode="ephemeral"
    )
    assert session.navigation_status == 403

    for _ in range(40):
        if session.navigation_status == 200:
            break
        await asyncio.sleep(0.25)

    assert session.navigation_status == 200
    assert session.navigation_ok is True
    assert session.navigation_url == f"{site.base}/article"
    assert session.document_challenge is False


@pytest.mark.asyncio
@pytest.mark.usefixtures("chromium_available")
async def test_navigation_status_keeps_a_document_shown_while_goto_settles(
    manager: BrowserManager, site: _Site
) -> None:
    # The challenge replaces itself during goto's network-idle wait.
    session = await manager.open_session(
        session_id="s1", url=f"{site.base}/fast-clearing", profile_mode="ephemeral"
    )

    assert session.navigation_status == 200
    assert session.navigation_url == f"{site.base}/article"


@pytest.mark.asyncio
@pytest.mark.usefixtures("chromium_available")
@pytest.mark.parametrize("path", ["/stuck", "/stuck-403"])
async def test_fetch_fails_when_a_challenge_never_clears(
    manager: BrowserManager, site: _Site, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    monkeypatch.setattr(browser_backend, "RESOLVE_CHALLENGE_SECONDS", 3.0)

    result = await BrowserFetchBackend(manager).fetch(f"{site.base}{path}", timeout=60)

    assert result.is_error is True
    assert "security check did not clear" in result.output
    assert result.metadata["browser_failure_category"] == "challenge_unresolved"
    assert result.metadata["browser_challenge_state"] == "challenged"
    assert result.metadata["browser_challenge_resolved"] is False
    assert site.hits[path] == 1


@pytest.mark.asyncio
@pytest.mark.usefixtures("chromium_available")
async def test_fetch_returns_the_page_a_challenge_navigates_to(
    manager: BrowserManager, site: _Site
) -> None:
    result = await BrowserFetchBackend(manager).fetch(f"{site.base}/self-clearing", timeout=60)

    assert result.is_error is False, result.output
    assert "Paragraph 11 describes the observed sample" in result.output
    assert result.metadata["browser_challenge_attempted"] is True
    assert result.metadata["browser_challenge_resolved"] is True
    assert result.metadata["browser_challenge_clicked"] is False
    # The challenge cleared by itself; the fetch never loaded the URL again.
    assert site.hits["/self-clearing"] == 1


@pytest.mark.asyncio
@pytest.mark.usefixtures("chromium_available")
async def test_fetch_clicks_the_challenge_checkbox_once(
    manager: BrowserManager, site: _Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(challenge, "CLOUDFLARE_CHALLENGE_HOST", "localhost")

    result = await BrowserFetchBackend(manager).fetch(f"{site.base}/checkbox", timeout=60)

    assert result.is_error is False, result.output
    assert "Paragraph 11 describes the observed sample" in result.output
    assert result.metadata["browser_challenge_resolved"] is True
    assert result.metadata["browser_challenge_clicked"] is True
    assert site.hits["/checkbox"] == 1


@pytest.mark.asyncio
@pytest.mark.usefixtures("chromium_available")
async def test_fetch_clicks_the_checkbox_of_a_challenge_page_without_the_header(
    manager: BrowserManager, site: _Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(challenge, "CLOUDFLARE_CHALLENGE_HOST", "localhost")

    result = await BrowserFetchBackend(manager).fetch(
        f"{site.base}/checkbox-headerless", timeout=60
    )

    assert result.is_error is False, result.output
    assert "Paragraph 11 describes the observed sample" in result.output
    assert result.metadata["browser_challenge_clicked"] is True


@pytest.mark.asyncio
@pytest.mark.usefixtures("chromium_available")
async def test_fetch_clicks_a_checkbox_whose_frame_is_in_a_closed_shadow_root(
    manager: BrowserManager, site: _Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(challenge, "CLOUDFLARE_CHALLENGE_HOST", "localhost")

    result = await BrowserFetchBackend(manager).fetch(f"{site.base}/checkbox-in-shadow", timeout=60)

    assert result.is_error is False, result.output
    assert "Paragraph 11 describes the observed sample" in result.output
    assert result.metadata["browser_challenge_clicked"] is True


@pytest.mark.asyncio
@pytest.mark.usefixtures("chromium_available")
@pytest.mark.parametrize(
    "path", ["/checkbox-bordered", "/checkbox-translated", "/checkbox-slotted"]
)
async def test_fetch_clicks_the_checkbox_in_other_widget_frame_layouts(
    manager: BrowserManager, site: _Site, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    monkeypatch.setattr(challenge, "CLOUDFLARE_CHALLENGE_HOST", "localhost")

    result = await BrowserFetchBackend(manager).fetch(f"{site.base}{path}", timeout=60)

    assert result.is_error is False, result.output
    assert result.metadata["browser_challenge_clicked"] is True


@pytest.mark.asyncio
async def test_fetch_clicks_a_turnstile_checkbox_inside_closed_shadow_roots(
    chrome_manager: BrowserManager, site: _Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Cloudflare's layout: the widget frame sits in a closed shadow root of the
    # challenge page and the checkbox in a closed shadow root of the frame.
    monkeypatch.setattr(challenge, "CLOUDFLARE_CHALLENGE_HOST", "localhost")

    result = await BrowserFetchBackend(chrome_manager).fetch(
        f"{site.base}/turnstile-shadow", timeout=60
    )

    assert result.is_error is False, result.output
    assert "Paragraph 11 describes the observed sample" in result.output
    assert result.metadata["browser_challenge_clicked"] is True
    assert site.hits["/turnstile-shadow"] == 1


@pytest.mark.asyncio
@pytest.mark.usefixtures("chromium_available")
@pytest.mark.parametrize(
    "path",
    [
        "/checkbox-covered",
        "/checkbox-frame-covered",
        "/checkbox-shadow-covered",
        "/checkbox-label-open-button",
        "/checkbox-label-closed-button",
        "/checkbox-bordered-button",
        "/checkbox-mirrored",
        "/checkbox-slotted-mirrored",
        "/checkbox-slotted-3d",
    ],
)
async def test_fetch_does_not_press_a_covered_or_unmappable_checkbox(
    manager: BrowserManager, site: _Site, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    monkeypatch.setattr(challenge, "CLOUDFLARE_CHALLENGE_HOST", "localhost")
    monkeypatch.setattr(browser_backend, "RESOLVE_CHALLENGE_SECONDS", 6.0)

    result = await BrowserFetchBackend(manager).fetch(f"{site.base}{path}", timeout=60)

    assert result.is_error is True
    assert result.metadata["browser_challenge_clicked"] is False
    assert result.metadata["browser_challenge_state"] == "challenged"


@pytest.mark.asyncio
@pytest.mark.usefixtures("chromium_available")
@pytest.mark.parametrize("output_format", ["markdown", "html"])
async def test_fetch_reports_a_captcha_page_as_an_error(
    manager: BrowserManager, site: _Site, monkeypatch: pytest.MonkeyPatch, output_format: str
) -> None:
    monkeypatch.setattr(captcha_module, "_RECAPTCHA_HOSTS", frozenset({"localhost"}))

    result = await BrowserFetchBackend(manager).fetch(
        f"{site.base}/captcha", output_format=output_format, timeout=60
    )

    assert result.is_error is True
    assert result.metadata["browser_block_signal"] == "captcha:recaptcha"
    assert result.metadata["browser_failure_category"] == "captcha_required"
    assert "human-verification captcha (recaptcha)" in result.output


@pytest.mark.asyncio
@pytest.mark.usefixtures("chromium_available")
async def test_fetch_returns_an_article_with_a_comment_form_captcha(
    manager: BrowserManager, site: _Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(captcha_module, "_RECAPTCHA_HOSTS", frozenset({"localhost"}))

    result = await BrowserFetchBackend(manager).fetch(
        f"{site.base}/article-with-captcha-form", timeout=60
    )

    assert result.is_error is False, result.output
    assert "Paragraph 11 describes the observed sample" in result.output
