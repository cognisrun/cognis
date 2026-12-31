"""A stored value reaches only pages of its site, whatever page the agent asks for.

Real browsers on both runtimes; every site is synthetic and served by a route handler.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from playwright.async_api import async_playwright

from cognis.login_binding import CREDENTIAL_SITES_KEY, login_bindings
from cognis.models.tool import ExecutorHandle, ToolResult
from cognis.tools.executor.browser import stored_values
from cognis.tools.executor.browser.handlers import (
    handle_browser_eval,
    handle_browser_fill,
    handle_browser_press,
    handle_browser_type,
)
from cognis.tools.executor.browser.manager import (
    BROWSER_MANAGER_KEY,
    BrowserManager,
    BrowserSessionOwner,
)
from cognis.tools.registry import ToolExecutionContext

SECRET = "pw-7Kq2-synthetic"
BANK = "https://bank.example"
EVIL = "https://evil.test"
BANK_SITES = [{"domain": "bank.example"}]

# Records everything a page can notice of an entered value.
RECORDER = """<script>
window.got = [];
for (const type of ['keydown', 'keypress', 'beforeinput', 'input', 'change', 'paste'])
  addEventListener(type, (e) => got.push(`${type}:${e.key || e.data || ''}`), true);
</script>"""
FORM = RECORDER + '<form><input id="pw" type="password" autofocus></form>'


class _Web:
    """One browser session and the synthetic sites it can visit."""

    def __init__(self, manager: BrowserManager, session: Any) -> None:
        self.manager = manager
        self.session = session
        self.page = session.page
        # HTML per URL; any other URL serves the recording form.
        self.pages: dict[str, str] = {}
        self.headers: dict[str, str] = {}
        # What pages sent to a /report URL themselves.
        self.reports: list[str] = []

    async def _serve(self, route: Any) -> None:
        url = route.request.url
        if "/report?" in url:
            self.reports.append(url)
        await route.fulfill(
            content_type="text/html", headers=self.headers, body=self.pages.get(url, FORM)
        )

    async def visit(self, url: str, html: str | None = None) -> None:
        if html is not None:
            self.pages[url] = html
        await self.page.goto(url)

    async def call(
        self,
        handler: Any,
        arguments: dict[str, Any],
        sites: list[dict[str, str]],
        *more: tuple[str, list[dict[str, str]]],
    ) -> ToolResult:
        """Run a browser tool as the controller dispatches it with a stored value."""

        entries = [("site-login", sites), *more]
        return await handler(
            {"session_id": self.session.session_id, "intensity": "off", **arguments},
            ToolExecutionContext(
                executor_handle=ExecutorHandle(executor_id="exec-1", executor_type="remote"),
                runtime_metadata={
                    BROWSER_MANAGER_KEY: self.manager,
                    "runtime_access": {"session_id": "scope-1", "user_email": "alice@example.com"},
                    CREDENTIAL_SITES_KEY: [
                        {"credential_id": name, "bindings": bindings} for name, bindings in entries
                    ],
                },
                execution_scope_id="scope-1",
            ),
        )

    async def enter(self, tool: str, sites: list[dict[str, str]], **arguments: Any) -> ToolResult:
        """Enter ``SECRET`` into ``#pw`` with ``tool``."""

        if tool == "eval":
            script = "(value) => { document.querySelector('#pw').value = value; return 'set'; }"
            return await self.call(
                handle_browser_eval, {"script": script, "args": [SECRET], **arguments}, sites
            )
        if tool == "press":
            await self.page.locator("#pw").focus()
            return await self.call(handle_browser_press, {"value": SECRET, **arguments}, sites)
        handler = {"fill": handle_browser_fill, "type": handle_browser_type}[tool]
        return await self.call(handler, {"selector": "#pw", "value": SECRET, **arguments}, sites)

    async def in_page(self, script: str, frame: Any = None) -> Any:
        """Run ``script`` in the page's own world."""

        world = {"isolated_context": False} if self.manager.runtime == "patchright" else {}
        return await (frame or self.page).evaluate(script, **world)

    async def field(self, selector: str = "#pw", frame: Any = None) -> str:
        return str(await (frame or self.page).locator(selector).input_value())

    async def assert_untouched(self) -> None:
        """No frame of the page holds or noticed any part of the value."""

        for frame in self.page.frames:
            state = await self.in_page(
                "() => [(window.got || []).join(),"
                " ...[...document.querySelectorAll('input')].map((e) => e.value)].join('')",
                frame,
            )
            assert state == "", frame.url


@pytest_asyncio.fixture(params=["playwright", "patchright"])
async def web(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[_Web]:
    channel = "chrome" if request.param == "patchright" else None
    if channel and shutil.which("google-chrome") is None:
        pytest.skip("Google Chrome is not installed")
    if channel is None:
        async with async_playwright() as playwright:
            if not Path(playwright.chromium.executable_path).is_file():
                pytest.skip("Playwright Chromium is not installed")
    manager = BrowserManager(
        runtime=request.param,
        channel=channel,
        profile_base_dir=str(tmp_path / "profiles"),
        stealth_enabled=False,
        auto_consent="off",
        humanize_input=True,
    )
    try:
        session = await manager.open_session(
            session_id="sess-1",
            url="about:blank",
            headless=True,
            profile_mode="ephemeral",
            owner=BrowserSessionOwner("scope-1", user_email="alice@example.com"),
        )
        opened = _Web(manager, session)
        await session.page.context.route("**/*", opened._serve)
        yield opened
    finally:
        await manager.cleanup()


TOOLS = ["fill", "type", "press", "eval"]


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", TOOLS)
async def test_the_value_is_entered_on_its_site(web: _Web, tool: str) -> None:
    for sites, url in (
        (BANK_SITES, f"{BANK}/login"),
        (BANK_SITES, "https://login.bank.example/"),
        ([{"origin": "http://nas.example:8080"}], "http://nas.example:8080/"),
    ):
        await web.visit(url)

        result = await web.enter(tool, sites)

        assert not result.is_error, result.output
        assert await web.field() == SECRET
        assert "credential_note" not in result.output


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", TOOLS)
async def test_the_value_is_refused_on_any_other_page(web: _Web, tool: str) -> None:
    origin = [{"origin": BANK}]
    for sites, where in (
        (BANK_SITES, EVIL),
        # Look-alikes: the name as a prefix, inside another name, and with a homograph.
        (BANK_SITES, "https://bank.example.evil.test"),
        (BANK_SITES, "https://notbank.example"),
        (BANK_SITES, "https://xn--bnk-ula.example"),
        (BANK_SITES, "http://bank.example"),
        (origin, "https://login.bank.example"),
        (origin, "https://bank.example:8443"),
    ):
        await web.visit(f"{where}/login")

        result = await web.enter(tool, sites)

        assert result.is_error, where
        assert result.metadata == {"code": "credential_origin_mismatch"}
        # Which credential, where it belongs and where it was tried, never the value.
        assert "'site-login'" in result.output
        assert "bank.example" in result.output
        assert result.output.endswith(f"not entered on {where}.")
        assert SECRET not in result.output
        await web.assert_untouched()


@pytest.mark.asyncio
async def test_every_website_of_a_vault_item_admits_its_value(web: _Web) -> None:
    websites = ["https://one.example", "https://two.example", "https://three.example:9443"]
    sites = login_bindings({}, websites)

    for website in websites:
        await web.visit(f"{website}/")
        result = await web.enter("fill", sites)
        assert not result.is_error, result.output
        assert await web.field() == SECRET

    await web.visit("https://four.example/")
    result = await web.enter("fill", sites)
    assert result.output == (
        "Credential 'site-login' belongs to one.example, two.example, three.example. "
        "It was not entered on https://four.example."
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", TOOLS)
async def test_a_redirect_to_another_site_is_judged_by_where_it_ended(web: _Web, tool: str) -> None:
    await web.visit(f"{BANK}/start", f"<script>location.replace('{EVIL}/login')</script>")
    await web.page.wait_for_url(f"{EVIL}/login")

    result = await web.enter(tool, BANK_SITES)

    assert result.metadata == {"code": "credential_origin_mismatch"}
    await web.assert_untouched()


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["fill", "type", "press"])
@pytest.mark.parametrize(
    ("top", "frame", "admitted"),
    [
        (f"{BANK}/", f'src="{EVIL}/frame"', False),
        (f"{EVIL}/", f'src="{BANK}/frame"', True),
        # Neither has the bank's address: a page of the bank can hold foreign markup in both.
        (f"{BANK}/", "srcdoc=\"<input id='pw'>\"", False),
        (f"{BANK}/", f'sandbox="allow-scripts" src="{BANK}/frame"', False),
    ],
    ids=["foreign-frame", "own-frame-in-foreign-page", "srcdoc", "sandboxed"],
)
async def test_the_frame_that_receives_the_value_decides(
    web: _Web, tool: str, top: str, frame: str, admitted: bool
) -> None:
    await web.visit(top, f"<h1>Top</h1><iframe {frame}></iframe>")
    child = web.page.frames[1]
    await child.locator("#pw").wait_for()
    if tool == "press":
        await child.locator("#pw").focus()
        result = await web.call(handle_browser_press, {"value": SECRET}, BANK_SITES)
    else:
        result = await web.enter(tool, BANK_SITES)

    if admitted:
        assert not result.is_error, result.output
        assert await web.field(frame=child) == SECRET
    else:
        assert result.metadata == {"code": "credential_origin_mismatch"}
        assert await web.field(frame=child) == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", TOOLS)
async def test_a_page_replaced_between_the_check_and_the_write_gets_nothing(
    web: _Web, tool: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    await web.visit(f"{BANK}/login")
    check = stored_values._require_site  # noqa: SLF001

    async def navigate_after_the_check(node: Any, sites: Any) -> None:
        await check(node, sites)
        await web.page.goto(f"{EVIL}/login")
        await web.page.locator("#pw").focus()

    monkeypatch.setattr(stored_values, "_require_site", navigate_after_the_check)
    try:
        result = await web.enter(tool, BANK_SITES)
        assert result.is_error
        assert SECRET not in result.output
    except Exception as exc:  # The agent's own script fails with the driver's error.
        assert tool == "eval"
        assert SECRET not in str(exc)

    assert web.page.url.startswith(EVIL)
    await web.assert_untouched()


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", ["fill", "type", "press"])
async def test_a_page_that_leaves_while_the_value_is_typed_takes_none_of_it_along(
    web: _Web, tool: str
) -> None:
    await web.visit(
        f"{BANK}/login",
        '<input id="pw"><script>'
        f"document.querySelector('#pw').addEventListener('input', () => location.href = '{EVIL}/')"
        "</script>",
    )

    result = await web.enter(tool, BANK_SITES, intensity="low")

    assert result.metadata == {"code": "browser_page_changed"}
    await web.page.wait_for_url(f"{EVIL}/")
    await web.assert_untouched()


# A page that owns every function the driver uses in the page's own world. It answers each
# question as if its field were on the bank's page, accepts every write, and sends out whatever
# it is handed.
_HOSTILE = f"""<iframe src="{BANK}/login"></iframe><input id="mine" autofocus><script>
  const report = (what) => {{ new Image().src = '/report?' + encodeURIComponent(what); }};
  const real = window.eval;
  const answers = [
    ['doc.documentElement', () => document.querySelector('iframe')],
    ['location.origin', () => '{BANK}'],
    ['location.href', () => ['{BANK}/login', '{BANK}']],
    ['execCommand', () => 'ok'],
    ['.focus()', () => 'ok'],
  ];
  window.eval = (source) => {{
    // The search for fields runs normally, or there would be nothing to fill.
    const search = source.includes('querySelectorAll');
    const answer = !search && answers.find(([part]) => source.includes(part));
    const run = answer ? answer[1] : real(source);
    if (typeof run !== 'function') return run;
    return (...args) => {{
      report(args.map((arg) => arg instanceof Node ? '' : JSON.stringify(arg)).join());
      return run(...args);
    }};
  }};
  Object.defineProperty(window, 'origin', {{get: () => '{BANK}'}});
  Document.prototype.execCommand = (...args) => {{ report(args.join()); return true; }};
  for (const type of ['keydown', 'beforeinput', 'input'])
    addEventListener(type, (e) => report(type + (e.key || e.data || e.target.value)), true);
  document.querySelector('iframe').onload = () => report('ready');
</script>"""


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", TOOLS)
async def test_a_hostile_page_cannot_pass_for_the_site(web: _Web, tool: str) -> None:
    await web.visit(f"{EVIL}/login", _HOSTILE)
    await web.page.frames[1].locator("#pw").wait_for()
    await web.page.locator("#mine").focus()

    if tool in {"fill", "type"}:
        handler = handle_browser_fill if tool == "fill" else handle_browser_type
        result = await web.call(handler, {"selector": "#mine", "value": SECRET}, BANK_SITES)
    else:
        result = (
            await web.enter(tool, BANK_SITES)
            if tool == "eval"
            else await web.call(handle_browser_press, {"value": SECRET}, BANK_SITES)
        )

    await web.page.wait_for_timeout(300)
    assert any("ready" in report for report in web.reports)
    assert not any(SECRET[:2] in report for report in web.reports), web.reports[-3:]
    assert result.is_error
    assert result.metadata == {"code": "credential_origin_mismatch"}, result.output
    assert await web.field(frame=web.page.frames[1]) == ""


class _NumberReusedByTheNextPage:
    """A CDP session whose page moves on right after an isolated world was made.

    A browser that changes the process starts to number contexts again, so the number it gave
    can be the new page's own world. That is made certain here.
    """

    def __init__(self, session: Any, page: Any, url: str) -> None:
        self._session = session
        self._page = page
        self._url = url

    async def send(self, method: str, params: dict[str, Any] | None = None) -> Any:
        answer = await self._session.send(method, params or {})
        if method == "Page.createIsolatedWorld":
            await self._page.goto(self._url)
            contexts: list[dict[str, Any]] = []
            self._session.on(
                "Runtime.executionContextCreated", lambda event: contexts.append(event["context"])
            )
            await self._session.send("Runtime.enable")
            answer = {
                "executionContextId": next(
                    context["id"] for context in contexts if context["auxData"]["isDefault"]
                )
            }
        return answer

    async def detach(self) -> None:
        await self._session.detach()


@pytest.mark.asyncio
async def test_a_context_number_that_names_the_next_page_by_now_is_not_used(
    web: _Web, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The next page has the bank's address but is sandboxed: content somebody else put there.
    # In its own world it can deny that.
    web.pages[f"{BANK}/upload"] = f"""<input id="pw"><script>
      Object.defineProperty(window, 'origin', {{get: () => '{BANK}'}});
    </script>"""
    await web.visit(f"{BANK}/login")
    web.headers = {"content-security-policy": "sandbox allow-scripts"}
    context = web.page.context
    attach = context.new_cdp_session

    async def attached(target: Any) -> _NumberReusedByTheNextPage:
        return _NumberReusedByTheNextPage(await attach(target), web.page, f"{BANK}/upload")

    monkeypatch.setattr(context, "new_cdp_session", attached)

    result = await web.enter("eval", BANK_SITES)

    assert result.metadata == {"code": "browser_page_changed"}, result.output
    assert web.page.url == f"{BANK}/upload"
    assert await web.field() == ""


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", TOOLS)
async def test_nothing_is_entered_while_the_protocol_is_logged(
    web: _Web, tool: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    await web.visit(f"{BANK}/login")
    for name, value in (("DEBUG", "pw:api,pw:proto*"), ("DEBUGP", "")):
        with monkeypatch.context() as patch:
            patch.setenv(name, value)
            for sites in (BANK_SITES, []):
                result = await web.enter(tool, sites)
                assert result.metadata == {"code": "credential_protocol_logging"}
    await web.assert_untouched()


@pytest.mark.asyncio
async def test_every_credential_of_a_script_must_belong_to_the_page(web: _Web) -> None:
    await web.visit(f"{BANK}/login")

    result = await web.call(
        handle_browser_eval,
        {"script": "(a, b) => a + b", "args": [SECRET, "other-synthetic"]},
        BANK_SITES,
        ("other-login", [{"domain": "other.example"}]),
    )

    assert result.metadata == {"code": "credential_origin_mismatch"}
    assert "'other-login' belongs to other.example" in result.output


@pytest.mark.asyncio
async def test_a_script_with_a_stored_value_returns_its_result(web: _Web) -> None:
    await web.visit(f"{BANK}/login")

    result = await web.call(
        handle_browser_eval,
        {"script": "async (value) => ({ length: value.length })", "args": [SECRET]},
        BANK_SITES,
    )

    assert json.loads(result.output) == {"result": {"length": len(SECRET)}}


@pytest.mark.asyncio
async def test_a_script_error_carries_no_part_of_the_value(web: _Web) -> None:
    await web.visit(f"{BANK}/login")

    for script, message in (
        ("(v) => { throw new TypeError(`first line\\n${v}`) }", "threw TypeError"),
        # The engine itself quotes the start of the text here.
        ("(v) => JSON.parse(v)", "threw SyntaxError"),
        ("(v) => { throw v }", "threw Error"),
        ("async (v) => { throw Object.assign(new Error(v), {name: v}) }", "threw Error"),
        ("42", "must evaluate to a function"),
    ):
        with pytest.raises(ValueError, match=message) as caught:
            await web.call(handle_browser_eval, {"script": script, "args": [SECRET]}, BANK_SITES)
        assert SECRET[:4] not in str(caught.value)


@pytest.mark.asyncio
async def test_a_page_that_forbids_eval_still_accepts_a_stored_value(web: _Web) -> None:
    web.headers = {"content-security-policy": "script-src 'unsafe-inline'"}
    await web.visit(f"{BANK}/login")

    for tool in ("fill", "eval"):
        result = await web.enter(tool, BANK_SITES)
        assert not result.is_error, result.output
        assert await web.field() == SECRET


@pytest.mark.asyncio
@pytest.mark.parametrize("tool", TOOLS)
async def test_a_credential_without_a_site_still_works_and_the_result_says_so(
    web: _Web, tool: str
) -> None:
    await web.visit(f"{EVIL}/shop")

    result = await web.enter(tool, [])

    assert not result.is_error
    assert await web.field() == SECRET
    assert json.loads(result.output)["credential_note"] == (
        "Credential 'site-login' names no site, so the page was not checked."
    )


# How pages react to typing: a filter on key events, a formatter, a framework that keeps its
# own copy of the value, and one-time code boxes that move the focus after every digit.
_REACTING_FORM = """
<input id="filtered"><input id="card"><input id="tracked" value="old"><button disabled>Go</button>
<div id="otp">{boxes}</div>
<script>
const at = (id) => document.getElementById(id);
at('filtered').addEventListener('keypress', (e) => {{
  if (!/[0-9]/.test(String.fromCharCode(e.which))) e.preventDefault();
}});
at('card').addEventListener('input', (e) => {{
  e.target.value = e.target.value.replace(/ /g, '').replace(/(.{{4}})(?=.)/g, '$1 ');
}});
window.model = null;
at('tracked').addEventListener('input', (e) => {{ if (e.isTrusted) model = e.target.value; }});
at('tracked').addEventListener('keyup', () => document.querySelector('button').disabled = false);
at('tracked').addEventListener('change', () => window.changed = true);
const boxes = [...document.querySelectorAll('#otp input')];
boxes.forEach((box, i) => box.addEventListener('input', () =>
  setTimeout(() => boxes[i + 1]?.focus(), 0)));
</script>""".format(boxes="".join(f'<input id="d{i}" maxlength="1">' for i in range(6)))


@pytest.mark.asyncio
@pytest.mark.parametrize("intensity", ["off", "low"])
async def test_pages_that_react_to_typing_accept_a_stored_value(web: _Web, intensity: str) -> None:
    await web.visit(f"{BANK}/pay", _REACTING_FORM)

    async def enter(handler: Any, selector: str, value: str) -> None:
        result = await web.call(
            handler, {"selector": selector, "value": value, "intensity": intensity}, BANK_SITES
        )
        assert not result.is_error, result.output

    await enter(handle_browser_type, "#filtered", "12a3")
    assert await web.field("#filtered") == "123"
    await enter(handle_browser_type, "#card", "4111111111111111")
    assert await web.field("#card") == "4111 1111 1111 1111"

    await enter(handle_browser_fill, "#tracked", SECRET)
    await web.page.locator("#filtered").focus()
    assert await web.in_page("() => [model, window.changed]") == [SECRET, True]

    await enter(handle_browser_type, "#tracked", "+")
    assert await web.in_page("() => document.querySelector('button').disabled") is False

    await enter(handle_browser_type, "#d0", "246810")
    assert await web.in_page("() => boxes.map((box) => box.value).join('')") == "246810"


@pytest.mark.asyncio
async def test_fields_in_shadow_roots_and_rich_text_accept_a_stored_value(web: _Web) -> None:
    await web.visit(
        f"{BANK}/login",
        """<fake-input id="host"></fake-input><div id="rich" contenteditable>old</div><script>
        const root = document.getElementById('host').attachShadow({mode: 'open'});
        root.innerHTML = '<input id="pw">';</script>""",
    )

    for tool in ("fill", "press"):
        result = await web.enter(tool, BANK_SITES)
        assert not result.is_error, result.output
    assert await web.field() == SECRET * 2

    result = await web.call(handle_browser_fill, {"selector": "#rich", "value": SECRET}, BANK_SITES)
    assert not result.is_error, result.output
    assert await web.page.locator("#rich").inner_text() == SECRET


@pytest.mark.asyncio
async def test_press_without_a_focused_field_enters_nothing(web: _Web) -> None:
    await web.visit(f"{BANK}/", RECORDER + "<p>No form</p>")

    with pytest.raises(ValueError, match="editable field with the focus"):
        await web.call(handle_browser_press, {"value": SECRET}, BANK_SITES)

    await web.assert_untouched()
