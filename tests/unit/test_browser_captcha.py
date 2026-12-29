"""Real-Chromium checks of automatic captcha solving against synthetic widgets.

The pages mimic the DOM of reCAPTCHA v2, hCaptcha and a text-captcha gate on a
local server. A fake solve callable stands in for the controller's model.
"""

from __future__ import annotations

import asyncio
import base64
import json
import threading
import time
from collections.abc import AsyncIterator, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlparse

import pytest
import pytest_asyncio
from playwright.async_api import Page, async_playwright

from cognis.models.captcha import CAPTCHA_SOLVE_RPC_KEY
from cognis.models.tool import ExecutorHandle, ToolResult
from cognis.tools.executor.browser import captcha as captcha_module
from cognis.tools.executor.browser.captcha import (
    captcha_frame_role,
    detect_captcha,
    solve_captcha,
)
from cognis.tools.executor.browser.handlers import handle_browser_open
from cognis.tools.executor.browser.manager import BROWSER_MANAGER_KEY, BrowserManager
from cognis.tools.executor.web import handlers as web_handlers
from cognis.tools.executor.web.backends import browser as browser_backend
from cognis.tools.executor.web.backends.browser import BrowserFetchBackend
from cognis.tools.registry import ToolExecutionContext

_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)

_RECAPTCHA_PAGE = """<!doctype html><title>Protected</title><body style="margin:0">
<form><iframe id="anchor" src="/recaptcha/api2/anchor?k=site" title="reCAPTCHA"
  style="width:304px;height:78px;border:0;display:block"></iframe>
<textarea name="g-recaptcha-response" style="display:none"></textarea></form>
<div id="bf" style="visibility:hidden;position:absolute;left:10px;top:90px">
  <iframe id="bframe" src="/recaptcha/api2/bframe?k=site" style="width:420px;height:560px;border:0">
  </iframe></div>
<script>
const params = new URLSearchParams(location.search);
window.STATE = {
  clicks: [], verifies: 0, checkboxClicks: 0,
  passOnClick: params.get('pass') === '1',
  failVerifies: Number(params.get('fail') || 0),
  dynamic: params.get('dynamic') === '1',
  audio: params.get('audio') === '1',
  flicker: params.get('flicker') === '1',
};
// The widget re-renders: it leaves the page for a moment, then shows a challenge.
window.flicker = () => {
  const anchor = document.getElementById('anchor');
  const holder = anchor.parentNode;
  const next = anchor.nextSibling;
  anchor.remove();
  setTimeout(() => {
    holder.insertBefore(anchor, next);
    setTimeout(() => window.showChallenge(), 300);
  }, 400);
};
window.showChallenge = () => {
  document.getElementById('bframe').contentWindow.render();
  document.getElementById('bf').style.visibility = 'visible';
};
window.pass = () => {
  document.getElementById('bf').style.visibility = 'hidden';
  document.getElementById('anchor').contentWindow.check();
  document.querySelector('[name="g-recaptcha-response"]').value = 'token';
  // A gate page submits once solved and loads the page it protects.
  if (params.get('gate') === '1') location.replace(params.get('target') || '/article');
};
</script></body>"""

_RECAPTCHA_ANCHOR = """<!doctype html><body style="margin:0">
<span id="recaptcha-anchor" role="checkbox" aria-checked="false" tabindex="0"
  style="display:inline-block;margin:24px;width:28px;height:28px;border:2px solid #555"></span>
<script>
const box = document.getElementById('recaptcha-anchor');
window.check = () => box.setAttribute('aria-checked', 'true');
box.addEventListener('click', () => {
  const state = parent.STATE;
  state.checkboxClicks += 1;
  if (state.passOnClick) parent.pass();
  else if (state.flicker) setTimeout(() => parent.flicker(), 50);
  else setTimeout(() => parent.showChallenge(), 200);
});
</script></body>"""

_RECAPTCHA_BFRAME = """<!doctype html><body style="margin:0;font:14px sans-serif">
<div class="rc-imageselect-instructions"><div class="rc-imageselect-desc">Select all images
  with <strong>buses</strong><span id="more"></span></div></div>
<div id="rc-imageselect-target"></div>
<div class="rc-imageselect-incorrect-response" style="display:none">Please try again.</div>
<button id="recaptcha-verify-button" style="width:100px;height:40px">Verify</button>
<script>
const state = parent.STATE;
const target = document.getElementById('rc-imageselect-target');
window.render = () => {
  if (state.audio) { target.innerHTML = '<div style="height:200px">Press play</div>'; return; }
  if (state.dynamic) document.getElementById('more').textContent =
    '. Click verify once there are none left.';
  let html = '<table class="rc-imageselect-table-33"><tbody>';
  for (let row = 0; row < 3; row++) {
    html += '<tr>';
    for (let col = 0; col < 3; col++) {
      const index = row * 3 + col;
      html += `<td class="rc-imageselect-tile" data-index="${index}" ` +
        `style="width:110px;height:110px;background:hsl(${index * 40},60%,60%)"></td>`;
    }
    html += '</tr>';
  }
  target.innerHTML = html + '</tbody></table>';
  for (const cell of target.querySelectorAll('td')) cell.addEventListener('click', () => {
    state.clicks.push(Number(cell.dataset.index));
    if (!state.dynamic) { cell.classList.toggle('rc-imageselect-tileselected'); return; }
    cell.classList.add('rc-imageselect-dynamic-selected');
    setTimeout(() => {
      cell.classList.remove('rc-imageselect-dynamic-selected');
      cell.style.background = '#ccc';
    }, 300);
  });
};
document.getElementById('recaptcha-verify-button').addEventListener('click', () => {
  state.verifies += 1;
  if (state.verifies <= state.failVerifies) {
    document.querySelector('.rc-imageselect-incorrect-response').style.display = 'block';
    render();
    return;
  }
  parent.pass();
});
</script></body>"""

_HCAPTCHA_PAGE = """<!doctype html><title>Protected</title><body style="margin:0">
<iframe id="cb" src="/captcha/v1/abc/static/hcaptcha.html#frame=checkbox&id=0"
  style="width:300px;height:80px;border:0;display:block"></iframe>
<textarea name="h-captcha-response" style="display:none"></textarea>
<div id="ch" style="visibility:hidden;position:absolute;left:10px;top:90px">
  <iframe id="challenge" src="/captcha/v1/abc/static/hcaptcha.html#frame=challenge&id=0"
    style="width:400px;height:520px;border:0"></iframe></div>
<script>
const params = new URLSearchParams(location.search);
window.STATE = {clicks: [], points: [], submits: 0, mode: params.get('mode') || 'grid'};
window.showChallenge = () => {
  document.getElementById('challenge').contentWindow.render();
  document.getElementById('ch').style.visibility = 'visible';
};
window.pass = () => {
  document.getElementById('ch').style.visibility = 'hidden';
  document.querySelector('[name="h-captcha-response"]').value = 'token';
};
</script></body>"""

_HCAPTCHA_FRAME = """<!doctype html><body style="margin:0;font:14px sans-serif"><div id="root"></div>
<script>
const state = parent.STATE;
const root = document.getElementById('root');
if (location.hash.includes('frame=checkbox')) {
  root.innerHTML = '<div id="checkbox" role="checkbox" aria-checked="false" ' +
    'style="margin:20px;width:28px;height:28px;border:2px solid #555"></div>';
  document.getElementById('checkbox').addEventListener('click', () => parent.showChallenge());
}
window.render = () => {
  let body = '<h2 class="prompt-text" style="margin:0;height:40px">';
  if (state.mode === 'grid') {
    body += 'Please click each image containing a bicycle</h2><div class="task-grid" ' +
      'style="display:grid;grid-template-columns:repeat(3,110px);gap:4px;width:338px">';
    for (let index = 0; index < 9; index++) {
      body += `<div class="task-image" aria-pressed="false" data-index="${index}" ` +
        `style="width:110px;height:110px;background:hsl(${index * 40},50%,55%)"></div>`;
    }
    body += '</div>';
  } else {
    body += 'Please click on the star</h2><canvas id="area" width="380" height="380" ' +
      'style="display:block;background:#eee"></canvas>';
  }
  root.innerHTML = body + '<div class="button-submit" style="width:100px;height:36px;' +
    'background:#08f">Verify</div>';
  for (const tile of root.querySelectorAll('.task-image')) tile.addEventListener('click', () => {
    state.clicks.push(Number(tile.dataset.index));
    tile.setAttribute('aria-pressed', 'true');
  });
  const area = document.getElementById('area');
  if (area) area.addEventListener('click', (event) => {
    state.points.push([event.clientX, event.clientY]);
  });
  root.querySelector('.button-submit').addEventListener('click', () => {
    state.submits += 1;
    parent.pass();
  });
};
</script></body>"""

_TEXT_GATE = """<!doctype html><title>Check</title><body>
<form action="/text-gate/verify" method="get">
  <img src="/captcha.png" alt="captcha image" width="160" height="50">
  <input name="captcha" placeholder="Type the characters" style="width:160px">
  <input type="hidden" name="return" value="/start">
</form></body>"""

_DATA_FORM = """<!doctype html><title>Contact</title><body>
<form action="/text-gate/verify" method="get">
  <input name="email" placeholder="Email">
  <img src="/captcha.png" alt="captcha image" width="160" height="50">
  <input name="captcha" placeholder="Type the characters">
</form></body>"""

# Captcha-confirmed actions: submitting them could change state on the site.
_POST_GATE = _TEXT_GATE.replace('method="get"', 'method="post"').replace(
    '<input type="hidden" name="return" value="/start">',
    '<input type="hidden" name="action" value="delete-account">',
)
_POST_BUTTON_GATE = _TEXT_GATE.replace(
    "</form>", '<button formmethod="post">Confirm</button></form>'
)

_ARTICLE = (
    "<!doctype html><html><head><title>Field notes</title></head><body><main><article>"
    "<h1>Field notes</h1>"
    + "".join(
        f"<p>Paragraph {index} describes the observed sample in plain words, with enough "
        "detail for a reader to follow the method, the result and the remaining doubts.</p>"
        for index in range(12)
    )
    + "</article></main></body></html>"
)


class _Site:
    def __init__(self) -> None:
        self.text_answers: list[str] = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.base = f"http://127.0.0.1:{self.server.server_address[1]}"

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        site = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args: object) -> None:
                return

            def do_GET(self) -> None:
                url = urlparse(self.path)
                pages = {
                    "/recaptcha": _RECAPTCHA_PAGE,
                    "/recaptcha/api2/anchor": _RECAPTCHA_ANCHOR,
                    "/recaptcha/api2/bframe": _RECAPTCHA_BFRAME,
                    "/hcaptcha": _HCAPTCHA_PAGE,
                    "/captcha/v1/abc/static/hcaptcha.html": _HCAPTCHA_FRAME,
                    "/text-gate": _TEXT_GATE,
                    "/data-form": _DATA_FORM,
                    "/post-gate": _POST_GATE,
                    "/post-button-gate": _POST_BUTTON_GATE,
                    "/article": _ARTICLE,
                }
                if url.path in pages:
                    self._send("text/html", pages[url.path].encode())
                elif url.path == "/missing-with-feedback-captcha":
                    # A branded 404 whose feedback form carries a captcha.
                    self._send("text/html", _RECAPTCHA_PAGE.encode(), status=404)
                elif url.path == "/gone":
                    self._send("text/html", b"<!doctype html><title>Gone</title>", status=404)
                elif url.path == "/captcha.png":
                    self._send("image/png", _PNG)
                elif url.path == "/text-gate/verify":
                    answer = parse_qs(url.query).get("captcha", [""])[0]
                    site.text_answers.append(answer)
                    body = (
                        b"<!doctype html><title>Welcome</title>in"
                        if answer == "W7K2"
                        else _TEXT_GATE.encode()
                    )
                    self._send("text/html", body)
                else:
                    self.send_response(404)
                    self.end_headers()

            def _send(self, content_type: str, body: bytes, status: int = 200) -> None:
                self.send_response(status)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        return Handler


@pytest.fixture
def site(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Site]:
    # The synthetic widgets are served by the local server, not the providers.
    monkeypatch.setattr(captcha_module, "_RECAPTCHA_HOSTS", frozenset({"127.0.0.1"}))
    monkeypatch.setattr(captcha_module, "_HCAPTCHA_DOMAIN", "127.0.0.1")
    served = _Site()
    thread = threading.Thread(target=served.server.serve_forever, daemon=True)
    thread.start()
    try:
        yield served
    finally:
        served.server.shutdown()
        served.server.server_close()


@pytest_asyncio.fixture
async def page() -> AsyncIterator[Page]:
    async with async_playwright() as playwright:
        if not Path(playwright.chromium.executable_path).is_file():
            pytest.skip("Playwright Chromium is not installed")
        browser = await playwright.chromium.launch()
        try:
            yield await browser.new_page()
        finally:
            await browser.close()


def _session(page: Page) -> Any:
    return SimpleNamespace(page=page, input_lock=asyncio.Lock(), pointer_position=None)


class _FakeSolver:
    """Stands in for the controller: returns prepared answers and keeps requests."""

    def __init__(self, *answers: dict[str, Any]) -> None:
        self.answers = list(answers)
        self.requests: list[dict[str, Any]] = []

    async def __call__(self, request: dict[str, Any]) -> dict[str, Any]:
        self.requests.append(request)
        return self.answers.pop(0)


def _tiles(*tiles: int) -> dict[str, Any]:
    return {"ok": True, "tiles": list(tiles), "points": None, "text": None, "error": None}


async def _open(page: Page, url: str) -> Any:
    await page.goto(url)
    # Let the widget frames load.
    await page.wait_for_load_state("load")
    return _session(page)


async def _state(page: Page) -> dict[str, Any]:
    return await page.evaluate("() => window.STATE")


async def _solve(session: Any, solver: Any, seconds: float = 30.0) -> Any:
    return await solve_captcha(
        session, solver=solver, deadline=time.monotonic() + seconds, intensity="off"
    )


def test_frame_roles_follow_the_widget_urls() -> None:
    assert captcha_frame_role("https://www.google.com/recaptcha/api2/anchor?k=x") == (
        "recaptcha",
        "checkbox",
    )
    assert captcha_frame_role("https://www.recaptcha.net/recaptcha/enterprise/bframe?k=x") == (
        "recaptcha",
        "challenge",
    )
    # The invisible badge never shows a checkbox to click.
    assert captcha_frame_role("https://www.google.com/recaptcha/api2/anchor?size=invisible") is None
    assert captcha_frame_role(
        "https://newassets.hcaptcha.com/captcha/v1/abc/static/hcaptcha.html#frame=challenge&id=1"
    ) == ("hcaptcha", "challenge")
    assert (
        captcha_frame_role(
            "https://newassets.hcaptcha.com/captcha/v1/abc/static/hcaptcha.html"
            "#frame=checkbox&size=invisible"
        )
        is None
    )
    # Only the providers' own hosts count.
    assert captcha_frame_role("https://example.org/recaptcha/api2/anchor?k=x") is None
    assert captcha_frame_role("https://example.org/static/hcaptcha.html#frame=checkbox") is None


@pytest.mark.asyncio
async def test_recaptcha_grid_clicks_the_model_tiles_and_verifies(site: _Site, page: Page) -> None:
    session = await _open(page, f"{site.base}/recaptcha")
    solver = _FakeSolver(_tiles(0, 4, 8))

    outcome = await _solve(session, solver)

    assert outcome.as_dict() == {
        "provider": "recaptcha",
        "state": "solved",
        "rounds": 1,
        "failure": None,
    }
    state = await _state(page)
    assert state["clicks"] == [0, 4, 8]
    assert state["verifies"] == 1
    [request] = solver.requests
    assert request["kind"] == "grid"
    assert request["provider"] == "recaptcha"
    assert request["grid"] == {"rows": 3, "cols": 3}
    assert request["instruction"] == "Select all images with buses"
    image = base64.b64decode(request["image_b64"])
    assert request["mime"] == "image/png" and image.startswith(b"\x89PNG")
    # The tile table in CSS pixels: three 110 px cells and the default borders.
    assert 330 <= int.from_bytes(image[16:20], "big") <= 360


@pytest.mark.asyncio
async def test_recaptcha_try_again_starts_another_round(site: _Site, page: Page) -> None:
    session = await _open(page, f"{site.base}/recaptcha?fail=1")
    solver = _FakeSolver(_tiles(1, 2), _tiles(3))

    outcome = await _solve(session, solver)

    assert (outcome.solved, outcome.rounds, outcome.failure) == (True, 2, None)
    state = await _state(page)
    assert state["clicks"] == [1, 2, 3]
    assert state["verifies"] == 2


@pytest.mark.asyncio
async def test_recaptcha_dynamic_tiles_are_asked_again_until_none_are_left(
    site: _Site, page: Page
) -> None:
    session = await _open(page, f"{site.base}/recaptcha?dynamic=1")
    solver = _FakeSolver(_tiles(1, 3), _tiles(3), _tiles())

    outcome = await _solve(session, solver)

    assert (outcome.solved, outcome.rounds) == (True, 1)
    assert (await _state(page))["clicks"] == [1, 3, 3]
    assert len(solver.requests) == 3
    assert all("none left" in request["instruction"] for request in solver.requests)


@pytest.mark.asyncio
async def test_recaptcha_checkbox_alone_needs_no_model(site: _Site, page: Page) -> None:
    session = await _open(page, f"{site.base}/recaptcha?pass=1")
    solver = _FakeSolver()

    outcome = await _solve(session, solver)

    assert (outcome.solved, outcome.rounds) == (True, 0)
    assert solver.requests == []
    assert (await _state(page))["checkboxClicks"] == 1


@pytest.mark.asyncio
async def test_without_a_solver_the_widget_is_not_touched(site: _Site, page: Page) -> None:
    session = await _open(page, f"{site.base}/recaptcha?pass=1")

    outcome = await _solve(session, None)

    assert outcome.as_dict() == {
        "provider": "recaptcha",
        "state": "unsolved",
        "rounds": 0,
        "failure": "solver_unavailable",
    }
    assert (await _state(page))["checkboxClicks"] == 0


async def _raise_connection_error(_request: dict[str, Any]) -> dict[str, Any]:
    raise ConnectionError("The controller connection of this call is closed.")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("solver", "failure"),
    [
        (_FakeSolver({"ok": False, "error": "budget_exhausted"}), "budget_exhausted"),
        (_FakeSolver({"ok": False, "error": "invalid_model_output"}), "model_failed"),
        (_FakeSolver({"ok": False, "error": "binding_invalid"}), "solver_unavailable"),
        (_raise_connection_error, "solver_unavailable"),
    ],
)
async def test_solver_failures_end_the_attempt_with_their_code(
    site: _Site, page: Page, solver: Any, failure: str
) -> None:
    session = await _open(page, f"{site.base}/recaptcha")

    outcome = await _solve(session, solver)

    assert (outcome.solved, outcome.rounds, outcome.failure) == (False, 1, failure)
    assert (await _state(page))["clicks"] == []


@pytest.mark.asyncio
async def test_the_deadline_bounds_a_slow_model(site: _Site, page: Page) -> None:
    session = await _open(page, f"{site.base}/recaptcha")

    async def slow(_request: dict[str, Any]) -> dict[str, Any]:
        await asyncio.sleep(30)
        return _tiles(0)

    started = time.monotonic()
    outcome = await _solve(session, slow, seconds=3.0)

    assert (outcome.solved, outcome.failure) == (False, "still_challenged")
    assert time.monotonic() - started < 6
    assert (await _state(page))["clicks"] == []


@pytest.mark.asyncio
async def test_a_widget_that_re_renders_is_not_taken_for_a_passed_gate(
    site: _Site, page: Page
) -> None:
    session = await _open(page, f"{site.base}/recaptcha?flicker=1")
    solver = _FakeSolver(_tiles(5))

    outcome = await _solve(session, solver)

    assert (outcome.solved, outcome.rounds) == (True, 1)
    state = await _state(page)
    assert (state["clicks"], state["verifies"]) == ([5], 1)


@pytest.mark.asyncio
async def test_a_challenge_without_an_image_grid_is_unsupported(site: _Site, page: Page) -> None:
    session = await _open(page, f"{site.base}/recaptcha?audio=1")
    solver = _FakeSolver()

    outcome = await _solve(session, solver)

    assert (outcome.solved, outcome.failure) == (False, "unsupported")
    assert solver.requests == []


@pytest.mark.asyncio
async def test_hcaptcha_grid_selects_the_model_tiles(site: _Site, page: Page) -> None:
    session = await _open(page, f"{site.base}/hcaptcha")
    solver = _FakeSolver(_tiles(2, 5))

    outcome = await _solve(session, solver)

    assert (outcome.solved, outcome.rounds, outcome.provider) == (True, 1, "hcaptcha")
    state = await _state(page)
    assert state["clicks"] == [2, 5]
    assert state["submits"] == 1
    [request] = solver.requests
    assert request["grid"] == {"rows": 3, "cols": 3}
    assert request["instruction"] == "Please click each image containing a bicycle"


@pytest.mark.asyncio
async def test_hcaptcha_object_challenge_clicks_the_model_points(site: _Site, page: Page) -> None:
    session = await _open(page, f"{site.base}/hcaptcha?mode=points")
    solver = _FakeSolver(
        {"ok": True, "tiles": None, "points": [[200, 250]], "text": None, "error": None}
    )

    outcome = await _solve(session, solver)

    assert outcome.solved
    [request] = solver.requests
    assert request["kind"] == "points"
    image = base64.b64decode(request["image_b64"])
    # The whole challenge frame, in CSS pixels.
    assert int.from_bytes(image[16:20], "big") == 400
    [[x, y]] = (await _state(page))["points"]
    assert abs(x - 200) <= 1 and abs(y - 250) <= 1


@pytest.mark.asyncio
async def test_text_captcha_gate_is_filled_and_submitted(site: _Site, page: Page) -> None:
    session = await _open(page, f"{site.base}/text-gate")
    solver = _FakeSolver({"ok": True, "tiles": None, "points": None, "text": "W7K2", "error": None})

    outcome = await _solve(session, solver)

    assert (outcome.solved, outcome.rounds, outcome.provider) == (True, 1, "text")
    assert site.text_answers == ["W7K2"]
    assert await page.title() == "Welcome"
    [request] = solver.requests
    assert (request["kind"], request["instruction"]) == ("text", "Type the characters")


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ["/data-form", "/post-gate", "/post-button-gate"])
async def test_forms_that_are_not_get_captcha_gates_are_left_alone(
    site: _Site, page: Page, path: str
) -> None:
    session = await _open(page, f"{site.base}{path}")
    solver = _FakeSolver()

    found = await detect_captcha(session)
    outcome = await _solve(session, solver)

    assert found is None
    assert (outcome.solved, outcome.failure) == (False, "unsupported")
    assert solver.requests == [] and site.text_answers == []


@pytest.mark.asyncio
async def test_without_a_solver_a_text_gate_is_found_but_left_untouched(
    site: _Site, page: Page
) -> None:
    session = await _open(page, f"{site.base}/text-gate")
    before = await page.content()

    outcome = await _solve(session, None)

    assert (outcome.provider, outcome.failure) == ("text", "solver_unavailable")
    assert await page.content() == before
    assert site.text_answers == []


@pytest.mark.asyncio
async def test_the_deadline_also_bounds_browser_waits(site: _Site, page: Page) -> None:
    session = await _open(page, f"{site.base}/recaptcha?pass=1")
    # Another browser tool holds the pointer for longer than the solve may take.
    await session.input_lock.acquire()

    started = time.monotonic()
    outcome = await _solve(session, _FakeSolver(), seconds=2.0)

    assert (outcome.solved, outcome.failure) == (False, "still_challenged")
    assert time.monotonic() - started < 4
    assert (await _state(page))["checkboxClicks"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("with_solver", [True, False])
async def test_browser_open_reports_the_captcha_outcome(
    tmp_path: Path, site: _Site, with_solver: bool
) -> None:
    async with async_playwright() as playwright:
        if not Path(playwright.chromium.executable_path).is_file():
            pytest.skip("Playwright Chromium is not installed")
    manager = BrowserManager(
        runtime="playwright",
        channel=None,
        profile_base_dir=str(tmp_path / "profiles"),
        profile_mode_default="ephemeral",
        stealth_enabled=False,
        auto_consent="off",
        network_idle_after_dom_seconds=1,
        humanize_input=False,
    )
    solver = _FakeSolver(_tiles(0, 4))
    runtime_metadata: dict[str, Any] = {
        BROWSER_MANAGER_KEY: manager,
        "runtime_access": {
            "session_id": "scope-1",
            "conversation_id": "conversation-1",
            "user_email": "user@example.com",
            "agent_id": "agent-1",
        },
    }
    if with_solver:
        runtime_metadata[CAPTCHA_SOLVE_RPC_KEY] = solver
    context = ToolExecutionContext(
        executor_handle=ExecutorHandle(executor_id="exec-1", executor_type="in_process"),
        runtime_metadata=runtime_metadata,
        execution_scope_id="scope-1",
    )
    try:
        result = await handle_browser_open(
            {"session_id": "s1", "url": f"{site.base}/recaptcha", "profile_mode": "ephemeral"},
            context,
        )
    finally:
        await manager.cleanup()

    payload = json.loads(result.output)
    assert payload["captcha"] == (
        {"provider": "recaptcha", "state": "solved", "rounds": 1, "failure": None}
        if with_solver
        else {
            "provider": "recaptcha",
            "state": "unsolved",
            "rounds": 0,
            "failure": "solver_unavailable",
        }
    )
    assert len(solver.requests) == (1 if with_solver else 0)


class _VerificationShell:
    """A direct fetch that got the site's verification page instead of the content."""

    async def fetch(self, url: str, **_: Any) -> ToolResult:
        return ToolResult(
            output="Verify you are human by completing the action below.",
            metadata={
                "extracted_document": {
                    "extractor": "trafilatura_default",
                    "extraction_score": 12.0,
                    "title": "Please verify",
                    "semantic_quality": {"status": "blocked", "score": 5.0},
                }
            },
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("with_solver", [True, False])
async def test_web_fetch_browser_fallback_solves_a_recaptcha_gate(
    tmp_path: Path, site: _Site, monkeypatch: pytest.MonkeyPatch, with_solver: bool
) -> None:
    async with async_playwright() as playwright:
        if not Path(playwright.chromium.executable_path).is_file():
            pytest.skip("Playwright Chromium is not installed")
    # web_fetch upgrades every URL to HTTPS; the local test server speaks HTTP.
    monkeypatch.setattr(browser_backend, "sanitise_url", lambda url: url)
    manager = BrowserManager(
        runtime="playwright",
        channel=None,
        profile_base_dir=str(tmp_path / "profiles"),
        stealth_enabled=False,
        auto_consent="off",
        network_idle_after_dom_seconds=1,
        humanize_input=False,
    )
    monkeypatch.setattr(web_handlers, "fetch_backend_for", lambda *a, **k: _VerificationShell())
    monkeypatch.setattr(
        web_handlers, "get_browser_fetch_backend", lambda metadata: BrowserFetchBackend(manager)
    )
    solver = _FakeSolver(_tiles(2, 6))
    runtime_metadata: dict[str, Any] = {
        "web_fetch_backend": "direct",
        "web_fetch_fallback_browser": True,
        "web_browser_fetch_headed_fallback_enabled": False,
        "runtime_access": {"user_email": "user@example.com"},
    }
    if with_solver:
        runtime_metadata[CAPTCHA_SOLVE_RPC_KEY] = solver
    context = ToolExecutionContext(
        executor_handle=ExecutorHandle(executor_id="exec-1", executor_type="in_process"),
        runtime_metadata=runtime_metadata,
        execution_scope_id="scope-1",
    )
    try:
        result = await web_handlers.handle_web_fetch(
            {"url": f"{site.base}/recaptcha?gate=1", "timeout": 90}, context
        )
    finally:
        await manager.cleanup()

    metadata = result.metadata or {}
    if with_solver:
        assert not result.is_error, result.output
        assert "Paragraph 11 describes the observed sample" in result.output
        assert metadata["browser_captcha"] == {
            "provider": "recaptcha",
            "state": "solved",
            "rounds": 1,
            "failure": None,
        }
        [request] = solver.requests
        assert request["grid"] == {"rows": 3, "cols": 3}
    else:
        assert result.is_error
        assert metadata["browser_failure_category"] == "captcha_required"
        assert metadata["browser_block_signal"] == "captcha:recaptcha"
        assert solver.requests == []


@pytest_asyncio.fixture
async def fetch_manager(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Any]:
    async with async_playwright() as playwright:
        if not Path(playwright.chromium.executable_path).is_file():
            pytest.skip("Playwright Chromium is not installed")
    monkeypatch.setattr(browser_backend, "sanitise_url", lambda url: url)
    manager = BrowserManager(
        runtime="playwright",
        channel=None,
        profile_base_dir=str(tmp_path / "profiles"),
        stealth_enabled=False,
        auto_consent="off",
        network_idle_after_dom_seconds=1,
        humanize_input=False,
    )
    try:
        yield manager
    finally:
        await manager.cleanup()


async def _browser_fetch(manager: Any, url: str, solver: Any) -> ToolResult:
    return await BrowserFetchBackend(manager).fetch(
        url, timeout=60, options={browser_backend.CAPTCHA_SOLVER_OPTION: solver}
    )


@pytest.mark.asyncio
async def test_a_checked_widget_that_does_not_let_the_page_through_stays_an_error(
    site: _Site, fetch_manager: Any
) -> None:
    # The challenge is answered, but the page stays the captcha page.
    solver = _FakeSolver(_tiles(1))

    result = await _browser_fetch(fetch_manager, f"{site.base}/recaptcha", solver)

    metadata = result.metadata or {}
    assert result.is_error
    assert metadata["browser_failure_category"] == "captcha_required"
    assert metadata["browser_captcha"] == {
        "provider": "recaptcha",
        "state": "unsolved",
        "rounds": 1,
        "failure": "still_challenged",
    }


@pytest.mark.asyncio
async def test_a_gate_that_leads_to_an_http_error_is_not_a_fetched_page(
    site: _Site, fetch_manager: Any
) -> None:
    solver = _FakeSolver(_tiles(1))

    result = await _browser_fetch(
        fetch_manager, f"{site.base}/recaptcha?gate=1&target=/gone", solver
    )

    metadata = result.metadata or {}
    assert result.is_error
    assert metadata["browser_failure_category"] == "browser_navigation_failed"
    assert metadata["browser_navigation_status"] == 404
    assert metadata["browser_captcha"]["state"] == "solved"


@pytest.mark.asyncio
async def test_a_captcha_on_an_error_page_without_a_block_status_is_not_solved(
    site: _Site, fetch_manager: Any
) -> None:
    solver = _FakeSolver(_tiles(1))

    result = await _browser_fetch(
        fetch_manager, f"{site.base}/missing-with-feedback-captcha", solver
    )

    assert result.is_error
    assert (result.metadata or {})["browser_failure_category"] == "captcha_required"
    assert "browser_captcha" not in (result.metadata or {})
    assert solver.requests == []
