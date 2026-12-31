"""Site login adapters for ``web_fetch`` calls that carry a ``login``.

A generic form login breaks on every site redesign, so ``web_fetch`` only logs
in where a concrete adapter knows the site. An adapter checks whether the
browser profile is already logged in, logs in with the controller-resolved
``login`` values, and may read content through a site-specific path.

Secrets: the username, password and TOTP code only reach pages whose URL the
controller's ``binding`` admits (``cognis.login_binding``); a redirect to
another host makes the attempt ``unexpected_page``. The username is typed with
humanized keys; the password and code are set inside the field's own document
so no keystroke can carry them to a page that replaced it. Values are never
logged or returned.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, Protocol
from urllib.parse import urlsplit

from cognis.login_binding import binding_allows
from cognis.tools.executor.browser.human_timing import HumanTiming
from cognis.tools.executor.browser.humanizer import (
    PROFILES,
    humanize_click,
    normalize_intensity,
)
from cognis.tools.executor.browser.stored_values import StoredValueRefusedError, acting_url
from cognis.tools.executor.web.backends.reddit import (
    parse_reddit_comment_url,
    reddit_thread_document,
)
from cognis.tools.executor.web.extraction import ExtractedDocument

logger = logging.getLogger(__name__)

__all__ = [
    "LoginAdapter",
    "LoginOutcome",
    "LoginOutcomeCode",
    "RedditLoginAdapter",
    "adapter_for",
]


class LoginOutcomeCode(StrEnum):
    """How a login attempt ended."""

    OK = "ok"
    BAD_CREDENTIALS = "bad_credentials"
    TOTP_REQUIRED = "totp_required"
    CAPTCHA = "captcha"
    UNEXPECTED_PAGE = "unexpected_page"


@dataclass(frozen=True, slots=True)
class LoginOutcome:
    """Result of ``LoginAdapter.login``; ``detail`` is fixed, content-free text."""

    code: LoginOutcomeCode
    detail: str = ""

    @property
    def ok(self) -> bool:
        """Whether the profile is logged in."""

        return self.code is LoginOutcomeCode.OK


class LoginAdapter(Protocol):
    """Logs a browser page into one site and reads its content."""

    name: str
    domains: tuple[str, ...]

    async def is_logged_in(self, page: Any) -> bool:
        """Whether ``page``'s browser context holds a logged-in session for the site."""
        ...

    async def login(
        self,
        page: Any,
        *,
        username: str,
        password: str,
        totp: str | None,
        binding: dict[str, str],
        totp_binding: dict[str, str] | None = None,
        intensity: str = "low",
        timing: HumanTiming | None = None,
    ) -> LoginOutcome:
        """Log in through the site's form, typing only into pages ``binding`` admits.

        The one-time code is typed only where ``totp_binding`` (when given) admits
        the page as well. ``timing`` adds a pause before each submit.
        """
        ...

    async def fetch(
        self, page: Any, url: str, *, output_format: str = "markdown"
    ) -> ExtractedDocument | None:
        """Content of ``url`` through the site's own path, or ``None`` for normal extraction."""
        ...


class _BindingViolation(Exception):
    """The page left the hosts the login is bound to."""


_FOCUSED = "el => el.isConnected && el.getRootNode().activeElement === el"


async def _type_guarded(
    page: Any,
    locator: Any,
    value: str,
    *,
    bindings: tuple[dict[str, str], ...],
    intensity: str,
) -> Any:
    """Type ``value`` into the field ``locator`` finds now, while every binding admits the page.

    Used for the username only: real keys go to whichever document has focus,
    so a navigation racing a key can still deliver that one character to the
    next page. Passwords and codes use ``_set_secret``.

    All writes go through one element handle, which belongs to the document the
    field was found in: a navigation destroys that document's context, so the
    next write fails instead of reaching a same-named field on the next page.
    Before each key the page URL is checked against ``bindings`` and the field
    must still be attached and focused. Returns the handle for the submit key.
    """

    handle = await locator.element_handle()

    async def guard() -> None:
        if not all(binding_allows(binding, page.url) for binding in bindings):
            raise _BindingViolation
        try:
            focused = await handle.evaluate(_FOCUSED)
        except Exception as exc:  # The document is gone (navigation).
            raise _BindingViolation from exc
        if not focused:
            raise _BindingViolation

    # A write that still races a navigation fails on the destroyed context and
    # propagates; it never re-resolves the field in the new document.
    profile = PROFILES[normalize_intensity(intensity)]
    rng = random.Random()
    if not all(binding_allows(binding, page.url) for binding in bindings):
        raise _BindingViolation

    async def write(action: Any) -> None:
        await guard()
        try:
            await action()
        except Exception:
            await guard()  # A navigation makes this the binding violation it is.
            raise

    await humanize_click(page, handle, intensity=intensity, rng=rng)
    await write(lambda: handle.press("ControlOrMeta+a"))
    await write(lambda: handle.press("Delete"))
    for char in value:
        await write(lambda char=char: handle.type(char))
        if profile.inter_key_ms > 0:
            delay_ms = max(0.0, rng.gauss(profile.inter_key_ms, profile.inter_key_ms / 4))
            await asyncio.sleep(delay_ms / 1000)
    await guard()
    return handle


# Runs in the field's own document: it sets the value only while that document is
# still the one at the checked URL, through the native setter so framework
# inputs see it, then reports the change as a user edit would.
_SET_VALUE = """(el, [value, checkedUrl]) => {
    if (!el.isConnected || document.location.href !== checkedUrl) return false;
    el.focus();
    const setter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), "value").set;
    setter.call(el, value);
    el.dispatchEvent(new Event("input", {bubbles: true, composed: true}));
    el.dispatchEvent(new Event("change", {bubbles: true, composed: true}));
    return true;
}"""


async def _set_secret(
    page: Any, locator: Any, value: str, *, bindings: tuple[dict[str, str], ...]
) -> Any:
    """Set ``value`` on the field ``locator`` finds now, in that field's own document.

    Unlike typing, the value never passes through the page keyboard: one
    ``evaluate`` writes it inside the document the field belongs to, so a
    navigation makes the call fail (the context is gone) or the in-page check
    refuse, and the next document never receives any of it. The page must act for
    a URL that satisfies every binding, and the document must still be at that
    URL. Returns the field's handle for the submit key.
    """

    # The handle comes first: it belongs to the page checked next, or it is dead by then.
    handle = await locator.element_handle()
    try:
        checked_url = await acting_url(page)
    except StoredValueRefusedError as exc:
        raise _BindingViolation from exc
    if not all(binding_allows(binding, checked_url) for binding in bindings):
        raise _BindingViolation
    try:
        written = await handle.evaluate(_SET_VALUE, [value, checked_url])
    except Exception as exc:  # The document is gone (navigation).
        raise _BindingViolation from exc
    if not written:
        raise _BindingViolation
    return handle


async def _submit(
    page: Any,
    handle: Any,
    *,
    bindings: tuple[dict[str, str], ...],
    timing: HumanTiming | None = None,
) -> None:
    """Press Enter in ``handle``'s field while its document is still the bound page.

    ``timing`` first pauses as a person does before acting on a filled form.
    """

    if timing is not None:
        await timing.pause("think_before_action")
    if not all(binding_allows(binding, page.url) for binding in bindings):
        raise _BindingViolation
    try:
        await handle.press("Enter")
    except Exception as exc:  # The document is gone (navigation).
        raise _BindingViolation from exc


async def _visible(locator: Any) -> bool:
    try:
        return bool(await locator.first.is_visible())
    except Exception:  # Detached or navigating; the next poll decides.
        return False


_CAPTCHA_FRAMES = (
    'iframe[src*="recaptcha"], iframe[src*="hcaptcha"], iframe[src*="challenges.cloudflare.com"]'
)


class RedditLoginAdapter:
    """Reddit login through ``/login/`` and threads through the logged-in ``.json`` API.

    The form fields are matched by name (``username``, ``password``) and the
    one-time code by ``autocomplete="one-time-code"``; Playwright CSS selectors
    pierce the open shadow roots of Reddit's ``faceplate-text-input``.
    ``base_url`` exists so tests can serve a Reddit-like site locally.

    The outcome of a submitted step comes from Reddit's own answer to the
    form's POST: 200 signed in, 202 the one-time code is required, 400 the
    login (wrong credentials or a distrusted browser) or the code was refused,
    401 Reddit refused the page's reCAPTCHA token. The page's text is the
    fallback.
    """

    name = "reddit"
    domains: tuple[str, ...] = ("reddit.com",)

    _USERNAME = 'input[name="username"]'
    _PASSWORD = 'input[name="password"]'
    _OTP = 'input[autocomplete="one-time-code"], input[name="appOtp"]'
    # Reddit names the identifier the way it was entered: "username" or "email".
    _BAD_CREDENTIALS = "text=/(invalid|incorrect) (username|email) or password/i"
    # Reddit answers a browser it distrusts exactly like a wrong password.
    _LOGIN_REFUSED = (
        "Reddit refused the login. Either the username or password is wrong, "
        "or Reddit distrusts this browser."
    )
    _LOGIN_POST = "/svc/shreddit/account/login"
    _OTP_POST = "/svc/shreddit/account/login/otp"

    def __init__(
        self,
        *,
        base_url: str = "https://www.reddit.com",
        settle_timeout_seconds: float = 20.0,
        comment_limit: int = 200,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.settle_timeout_seconds = settle_timeout_seconds
        self.comment_limit = comment_limit

    async def _on_site(self, page: Any) -> None:
        if not _same_origin(page.url, self.base_url):
            await page.goto(f"{self.base_url}/", wait_until="domcontentloaded")

    async def _fetch_json(self, page: Any, path: str) -> tuple[int, Any]:
        """``path`` fetched in-page on the site's origin, or ``(0, None)`` off it.

        In-page so the request carries the profile's cookies and the browser's
        own fingerprint. Only a document on the site's origin may ask, and only
        a response that ended on that origin counts, so a redirect elsewhere can
        never answer for the site.
        """

        origin = _origin(self.base_url)
        if _origin(page.url) != origin:
            return 0, None
        result = await page.evaluate(
            """async ([path, origin]) => {
                if (location.origin !== origin) return {status: 0, text: ""};
                const response = await fetch(path, {
                    credentials: "include",
                    headers: {Accept: "application/json"},
                });
                if (new URL(response.url).origin !== origin) return {status: 0, text: ""};
                return {status: response.status, text: await response.text()};
            }""",
            [path, origin],
        )
        try:
            return int(result["status"]), json.loads(result["text"])
        except (KeyError, TypeError, ValueError):
            return int(result.get("status") or 0), None

    async def _fetch_json_settled(self, page: Any, path: str) -> tuple[int, Any]:
        """``_fetch_json`` on the site, once more if a navigation replaced the document.

        A login page can still be redirecting when the caller asks (its cookie is
        set before ``location`` moves), which destroys the fetching document.
        """

        await self._on_site(page)
        try:
            return await self._fetch_json(page, path)
        except Exception:  # Driver error (playwright or patchright); a second one propagates.
            await page.wait_for_load_state("domcontentloaded")
            await self._on_site(page)
            return await self._fetch_json(page, path)

    async def is_logged_in(self, page: Any) -> bool:
        """Whether ``/api/me.json`` names a user for the page's cookies."""

        return _names_user(*await self._fetch_json_settled(page, "/api/me.json"))

    async def login(
        self,
        page: Any,
        *,
        username: str,
        password: str,
        totp: str | None,
        binding: dict[str, str],
        totp_binding: dict[str, str] | None = None,
        intensity: str = "low",
        timing: HumanTiming | None = None,
    ) -> LoginOutcome:
        """Fill the login form, then the one-time code if Reddit asks for it."""

        await page.goto(f"{self.base_url}/login/", wait_until="domcontentloaded")
        username_field = page.locator(self._USERNAME)
        try:
            await username_field.first.wait_for(
                state="visible", timeout=self.settle_timeout_seconds * 1000
            )
        except Exception:
            if await _visible(page.locator(_CAPTCHA_FRAMES)):
                return LoginOutcome(LoginOutcomeCode.CAPTCHA, "The login page shows a captcha.")
            return LoginOutcome(LoginOutcomeCode.UNEXPECTED_PAGE, "No login form was found.")
        # HTTP status of Reddit's answer to each submitted step, by form path;
        # ``None`` while the step's POST is sent and not answered yet.
        answers: dict[str, int | None] = {}

        def step_path(request: Any) -> str | None:
            path = urlsplit(str(request.url)).path
            if (
                path in (self._LOGIN_POST, self._OTP_POST)
                and request.method == "POST"
                and _same_origin(request.url, self.base_url)
            ):
                return path
            return None

        def record_request(request: Any) -> None:
            path = step_path(request)
            if path is not None:
                answers[path] = None

        def record_answer(response: Any) -> None:
            path = step_path(response.request)
            if path is not None:
                answers[path] = response.status
                logger.info(
                    "web_fetch login adapter=reddit step=%s status=%s",
                    "otp" if path == self._OTP_POST else "password",
                    response.status,
                )

        page.on("request", record_request)
        page.on("response", record_answer)
        try:
            await _type_guarded(
                page, username_field.first, username, bindings=(binding,), intensity=intensity
            )
            password_field = await _set_secret(
                page, page.locator(self._PASSWORD).first, password, bindings=(binding,)
            )
            await _submit(page, password_field, bindings=(binding,), timing=timing)
            outcome = await self._settle(page, answers)
            if outcome.code is LoginOutcomeCode.TOTP_REQUIRED and totp:
                # The code goes only where both the login and its own credential may go.
                otp_bindings = (binding,) if totp_binding is None else (binding, totp_binding)
                otp_field = await _set_secret(
                    page, page.locator(self._OTP).first, totp, bindings=otp_bindings
                )
                await _submit(page, otp_field, bindings=otp_bindings, timing=timing)
                outcome = await self._settle(page, answers, otp_sent=True)
        except _BindingViolation:
            return LoginOutcome(
                LoginOutcomeCode.UNEXPECTED_PAGE,
                "The login page moved outside the site the credential is bound to.",
            )
        finally:
            page.remove_listener("request", record_request)
            page.remove_listener("response", record_answer)
        logger.info("web_fetch login adapter=reddit outcome=%s", outcome.code.value)
        return outcome

    async def _settle(
        self, page: Any, answers: dict[str, int | None], *, otp_sent: bool = False
    ) -> LoginOutcome:
        """Wait until Reddit answered the submitted step or the page shows a decided state.

        While the step's POST is unanswered the page is not judged: what it
        shows then (a reCAPTCHA frame, an earlier message) predates the answer.
        """

        answer_path = self._OTP_POST if otp_sent else self._LOGIN_POST
        deadline = time.monotonic() + self.settle_timeout_seconds
        while time.monotonic() < deadline:
            status = answers.get(answer_path)
            if answer_path in answers and status is None:
                await asyncio.sleep(0.25)
                continue
            if status == 400:
                return LoginOutcome(
                    LoginOutcomeCode.BAD_CREDENTIALS,
                    "Reddit rejected the one-time code." if otp_sent else self._LOGIN_REFUSED,
                )
            if status == 401:
                return LoginOutcome(
                    LoginOutcomeCode.CAPTCHA,
                    "Reddit did not accept the login page's reCAPTCHA check.",
                )
            if await self.is_logged_in_here(page):
                return LoginOutcome(LoginOutcomeCode.OK)
            if await _visible(page.locator(self._BAD_CREDENTIALS)):
                return LoginOutcome(LoginOutcomeCode.BAD_CREDENTIALS, self._LOGIN_REFUSED)
            if await _visible(page.locator(self._OTP)) and not otp_sent:
                return LoginOutcome(
                    LoginOutcomeCode.TOTP_REQUIRED, "Reddit asks for a one-time code."
                )
            if await _visible(page.locator(_CAPTCHA_FRAMES)):
                return LoginOutcome(LoginOutcomeCode.CAPTCHA, "The login page shows a captcha.")
            await asyncio.sleep(0.25)
        if otp_sent and await _visible(page.locator(self._OTP)):
            return LoginOutcome(
                LoginOutcomeCode.BAD_CREDENTIALS, "Reddit rejected the one-time code."
            )
        return LoginOutcome(
            LoginOutcomeCode.UNEXPECTED_PAGE, "The login did not reach a known state in time."
        )

    async def is_logged_in_here(self, page: Any) -> bool:
        """Logged-in check from the current page, without navigating away from it."""

        if not _same_origin(page.url, self.base_url):
            return False
        try:
            status, data = await self._fetch_json(page, "/api/me.json")
        except Exception:  # The page is navigating; poll again.
            return False
        return _names_user(status, data)

    async def fetch(
        self, page: Any, url: str, *, output_format: str = "markdown"
    ) -> ExtractedDocument | None:
        """A thread through ``<thread>/.json``; other Reddit pages use normal extraction."""

        thread = parse_reddit_comment_url(url)
        if thread is None:
            return None
        path = f"/r/{thread.subreddit}/comments/{thread.post_id}"
        if thread.slug:
            path += f"/{thread.slug}"
        path += f"/.json?raw_json=1&limit={self.comment_limit}"
        status, data = await self._fetch_json_settled(page, path)
        if status != 200 or data is None:
            logger.info("web_fetch login adapter=reddit thread_status=%s", status)
            return None
        return reddit_thread_document(
            data, requested_url=url, json_url=f"{self.base_url}{path}", output_format=output_format
        )


def _names_user(status: int, data: Any) -> bool:
    user = data.get("data") if status == 200 and isinstance(data, dict) else None
    return isinstance(user, dict) and bool(user.get("name"))


def _origin(url: str) -> str:
    """``scheme://host[:port]`` as the browser's ``location.origin`` spells it."""

    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return ""
    if not parts.scheme or not parts.hostname:
        return ""
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    default = {"https": 443, "http": 80}.get(parts.scheme)
    suffix = f":{port}" if port is not None and port != default else ""
    return f"{parts.scheme}://{host}{suffix}"


def _same_origin(url: str, base_url: str) -> bool:
    try:
        left, right = urlsplit(url), urlsplit(base_url)
    except ValueError:
        return False
    return (left.scheme, left.netloc) == (right.scheme, right.netloc)


_ADAPTERS: tuple[LoginAdapter, ...] = (RedditLoginAdapter(),)


def adapter_for(url: str) -> LoginAdapter | None:
    """The login adapter for ``url``'s host (the domain or a subdomain), if any."""

    try:
        host = (urlsplit(url).hostname or "").rstrip(".").lower()
    except ValueError:
        return None
    for adapter in _ADAPTERS:
        if any(host == domain or host.endswith(f".{domain}") for domain in adapter.domains):
            return adapter
    return None
