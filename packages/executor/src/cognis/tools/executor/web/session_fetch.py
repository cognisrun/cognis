"""``web_fetch`` calls that need their own browser session.

Two kinds of fetch skip the anonymous direct attempt and run in one browser
session from the start:

- credentialed fetches (the controller resolved ``credential_ref`` into
  ``auth_state`` or ``login``), in a persistent profile kept per user,
  credential and host, so a login is reused by later calls;
- anonymous Reddit threads, which Reddit serves to a real browser but blocks
  for plain HTTP clients; the HTTP JSON adapter remains for executors without
  a browser.

The session solves a captcha with the controller's solver when the call has
one, logs in through the site's login adapter when needed, reads the page
through the adapter's own path when it has one, and otherwise extracts the
rendered page like the browser fetch backend does.

Secrets: ``login`` values go only to ``LoginAdapter.login``. Nothing here logs
or returns them; results carry fixed texts and outcome codes.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import time
import uuid
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlparse

from cognis.models.tool import ToolResult
from cognis.tools.executor.browser.captcha import (
    captcha_is_main_content,
    detect_captcha,
    solve_captcha,
)
from cognis.tools.executor.browser.challenge import ChallengeOutcome
from cognis.tools.executor.browser.human_timing import HumanTiming
from cognis.tools.executor.browser.manager import BrowserSessionOwner
from cognis.tools.executor.web.backends.browser import (
    _CHALLENGE_STATUSES,
    BrowserFetchBackend,
    _acquire_profile_lock,
)
from cognis.tools.executor.web.backends.reddit import parse_reddit_comment_url
from cognis.tools.executor.web.extraction_process import ExtractionProcessUnavailable
from cognis.tools.executor.web.headers import clamp_timeout, sanitise_url
from cognis.tools.executor.web.login_adapters import LoginAdapter, LoginOutcome, LoginOutcomeCode
from cognis.tools.executor.web.login_adapters import adapter_for as _adapter_for

logger = logging.getLogger(__name__)

# Fetch time kept for reading the page after a captcha or a login, at most
# half of what is left.
_READ_RESERVE_SECONDS = 5.0
# Playwright's protocol log prints every evaluate argument, which would include
# the password set into the login form.
_PROTOCOL_NAMESPACE = "pw:protocol"


def adapter_for(url: str) -> LoginAdapter | None:
    """The site login adapter for ``url``; tests replace it to serve a local site."""
    return _adapter_for(url)


def protocol_logging_enabled(environ: Mapping[str, str] = os.environ) -> bool:
    """Whether ``DEBUG`` may turn on Playwright's protocol log for this process.

    Any pattern that matches ``pw:protocol`` (``*`` matches anything, as in the
    ``debug`` package) counts; exclusions (``-pattern``) are not trusted.
    """
    for token in re.split(r"[,\s]+", environ.get("DEBUG", "")):
        if not token or token.startswith("-"):
            continue
        pattern = ".*".join(re.escape(part) for part in token.split("*"))
        if re.fullmatch(pattern, _PROTOCOL_NAMESPACE):
            return True
    return False


def _page_url(page: Any) -> str:
    return str(getattr(page, "url", "") or "")


def _captcha_code(metadata: Mapping[str, Any]) -> str:
    """``provider:state:failure`` of the last captcha solve, for logs."""
    captcha = metadata.get("browser_captcha")
    if not isinstance(captcha, dict):
        return "none"
    return f"{captcha.get('provider')}:{captcha.get('state')}:{captcha.get('failure') or '-'}"


def _outcome_code(result: ToolResult | None) -> str:
    if result is None or not result.is_error:
        return "ok"
    return str((result.metadata or {}).get("browser_failure_category") or "error")


def _error(output: str, category: str, **metadata: Any) -> ToolResult:
    return ToolResult(
        output=output,
        is_error=True,
        metadata={"browser_failure_category": category, **metadata},
    )


def browser_session_fetch(
    arguments: dict[str, Any],
    *,
    url: str,
    browser: BrowserFetchBackend | None,
    owner: dict[str, str],
    solver: Any,
    human_timing: str,
) -> BrowserSessionFetch | ToolResult | None:
    """The session fetch for this call, a fixed refusal, or ``None`` for the backend chain.

    ``browser`` is the browser backend the call may use (``None`` when the
    executor has none or the backend order excludes it).
    """
    login = arguments.get("login")
    auth_state = arguments.get("auth_state")
    login = login if isinstance(login, dict) else None
    auth_state = auth_state if isinstance(auth_state, dict) else None
    host = (urlparse(url).hostname or "").lower()
    user_email = str(owner.get("user_email") or "anonymous").strip().lower()
    session_owner = BrowserSessionOwner(
        execution_scope_id=str(owner.get("execution_scope_id") or "web-fetch").strip(),
        user_email=user_email,
    )
    timing = HumanTiming(human_timing)
    if login is None and auth_state is None:
        if browser is None or parse_reddit_comment_url(url) is None:
            return None
        digest = hashlib.sha256(f"{user_email}\0{host}".encode()).hexdigest()[:32]
        return BrowserSessionFetch(
            browser,
            # The browser fetch backend's anonymous profile for this host.
            profile_id=f"web-fetch-{digest}",
            owner=session_owner,
            solver=solver,
            timing=timing,
        )
    if protocol_logging_enabled():
        return _error(
            "web_fetch does not use a credential while the executor logs browser protocol "
            "traffic (DEBUG includes pw:protocol); remove it from DEBUG and restart the executor.",
            "credential_protocol_logging",
        )
    try:
        fetched_scheme = urlparse(sanitise_url(url)).scheme
    except ValueError:
        fetched_scheme = urlparse(url).scheme
    if fetched_scheme != urlparse(url).scheme:
        # The controller checked the credential against this URL's origin.
        return _error("web_fetch with a credential needs an https:// URL.", "credential_url_scheme")
    if login is not None and adapter_for(url) is None:
        return _error(
            f"No login adapter for {host}; save a browser_storage_state credential instead.",
            "login_adapter_missing",
        )
    if browser is None:
        return _error(
            "web_fetch with a credential needs the executor browser, which is not available "
            "or not in the web fetch backend order.",
            "browser_unavailable",
        )
    credential_id = str(arguments.get("credential_ref") or "").strip()
    # The account is part of the key: a credential replaced with another account's
    # values must not reuse a profile still signed in as the previous one.
    account = (
        str(login.get("username") or "")
        if login is not None
        else json.dumps(auth_state, sort_keys=True, default=str)
    )
    digest = hashlib.sha256(
        f"{user_email}\0{credential_id}\0{host}\0{account}".encode()
    ).hexdigest()[:32]
    return BrowserSessionFetch(
        browser,
        profile_id=f"web-fetch-login-{digest}",
        owner=session_owner,
        solver=solver,
        timing=timing,
        auth_state=auth_state,
        login=login,
    )


class BrowserSessionFetch:
    """One ``web_fetch`` in its own browser session; has the fetch backend's ``fetch``."""

    def __init__(
        self,
        browser: BrowserFetchBackend,
        *,
        profile_id: str,
        owner: BrowserSessionOwner,
        solver: Any,
        timing: HumanTiming,
        auth_state: dict[str, Any] | None = None,
        login: dict[str, Any] | None = None,
    ) -> None:
        self._browser = browser
        self._profile_id = profile_id
        self._owner = owner
        self._solver = solver if callable(solver) else None
        self._timing = timing
        self._auth_state = auth_state
        self._login = login
        self._options: dict[str, Any] = {}
        # Names this fetch's browser session and its log lines.
        self._fetch_id = uuid.uuid4().hex[:12]
        # HTTP status of the document the session showed last, for the log.
        self._shown_status: int | None = None

    @property
    def credentialed(self) -> bool:
        """Whether the fetch carries a credential."""
        return self._login is not None or self._auth_state is not None

    async def fetch(
        self,
        url: str,
        *,
        output_format: str = "markdown",
        timeout: int = 30,
        options: dict[str, Any] | None = None,
    ) -> ToolResult:
        """Fetch ``url`` in the profile, within ``timeout`` seconds."""
        self._options = dict(options or {})
        timeout = clamp_timeout(timeout)
        try:
            url = sanitise_url(url)
        except ValueError as exc:
            return ToolResult(output=str(exc), is_error=True)
        manager = self._browser.manager
        started = asyncio.get_running_loop().time()
        deadline = started + timeout
        try:
            async with asyncio.timeout_at(deadline):
                async with _acquire_profile_lock(manager, self._profile_id):
                    result = await self._fetch_in_session(
                        url, output_format=output_format, deadline=deadline
                    )
        except TimeoutError:
            result = _error(
                f"Browser fetch timed out after {timeout}s ({self._browser.mode}).",
                "browser_timeout",
            )
        status = (result.metadata or {}).get("browser_navigation_status")
        if self.credentialed and isinstance(status, int):
            # The error text quotes the final navigation URL, which a signed-in
            # redirect may have given a token; report the requested URL instead.
            result.output = f"The site returned HTTP {status} for {url} ({self._browser.mode})."
        kind = "credentialed" if self.credentialed else "reddit_thread"
        result.metadata = {
            **(result.metadata or {}),
            "browser_fetch_mode": self._browser.mode,
            "browser_profile_persistent": True,
            "browser_session_fetch": kind,
        }
        logger.info(
            "web: session fetch done fetch=%s kind=%s mode=%s outcome=%s status=%s seconds=%.1f",
            self._fetch_id,
            kind,
            self._browser.mode,
            _outcome_code(result),
            self._shown_status,
            asyncio.get_running_loop().time() - started,
        )
        return result

    async def _fetch_in_session(
        self, url: str, *, output_format: str, deadline: float
    ) -> ToolResult:
        browser = self._browser
        session_id = f"web-fetch-{self._fetch_id}"
        try:
            session = await browser.manager.open_session(
                session_id=session_id,
                url=url,
                headless=not browser.headed,
                auth_state=self._auth_state,
                profile_mode="persistent_local",
                profile_id=self._profile_id,
                wait_for_slot=True,
                wait_timeout_seconds=browser._wait_timeout_seconds,
                lifecycle="ephemeral",
                session_idle_seconds=browser._session_idle_seconds,
                navigation_timeout_seconds=browser._navigation_timeout_seconds,
                wait_until=browser._wait_until,
                network_idle_after_dom_seconds=browser._network_idle_after_dom_seconds,
                browser_settings={"auto_consent": "off"},
                owner=self._owner,
            )
        except Exception as exc:
            logger.warning(
                "web: session fetch open_session failed (%s, mode=%s)",
                type(exc).__name__,
                browser.mode,
            )
            return _error(
                f"Browser fetch failed to open session ({browser.mode}).",
                "browser_initialization_failed",
            )
        logger.info(
            "web: session fetch opened fetch=%s host=%s login=%s status=%s",
            self._fetch_id,
            urlparse(url).hostname,
            self._login is not None,
            getattr(session, "navigation_status", None),
        )
        try:
            return await self._read(session, url, output_format=output_format, deadline=deadline)
        except ExtractionProcessUnavailable as exc:
            return exc.tool_result()
        except Exception as exc:
            # Driver errors may quote page content or call arguments; keep only the type.
            logger.warning(
                "web: session fetch failed (%s, mode=%s)", type(exc).__name__, browser.mode
            )
            return _error(f"Browser fetch failed ({browser.mode}).", "browser_extraction_failed")
        finally:
            self._shown_status = getattr(session, "navigation_status", None)
            try:
                await browser.manager.close_session(session_id, owner=self._owner)
            except Exception:  # pragma: no cover - defensive
                logger.debug("web: session fetch cleanup failed", exc_info=True)

    async def _read(
        self, session: Any, url: str, *, output_format: str, deadline: float
    ) -> ToolResult:
        browser = self._browser
        metadata: dict[str, Any] = {}
        page = session.page
        adapter = adapter_for(url)
        login_adapter = adapter if self._login is not None else None
        # Before a pending login the page may be an error only because the
        # profile is signed out; its status counts once the login is settled.
        blocked = await self._pass_gates(
            session,
            url,
            check_status=login_adapter is None,
            deadline=deadline,
            metadata=metadata,
        )
        self._log_gates("initial", session, blocked, metadata)
        if blocked is not None:
            return blocked
        if login_adapter is not None:
            shown_url = _page_url(page)
            failure = await self._ensure_logged_in(session, login_adapter, deadline, metadata)
            if failure is not None:
                return failure
            # Read the requested page as the signed-in profile is shown it.
            if metadata["login"]["performed"] or _page_url(page) != shown_url:
                await page.goto(url, wait_until=browser._wait_until)
            blocked = await self._pass_gates(
                session, url, check_status=True, deadline=deadline, metadata=metadata
            )
            self._log_gates("after_login", session, blocked, metadata)
            if blocked is not None:
                return blocked
        shown_url = _page_url(page)
        if adapter is not None:
            try:
                document = await adapter.fetch(page, url, output_format=output_format)
                read_outcome = "none" if document is None else "used"
            except Exception as exc:
                # The site's own read failed (its request was refused or the page
                # navigated); the rendered page may still be readable.
                read_outcome = f"failed:{type(exc).__name__}"
                document = None
            logger.info(
                "web: session fetch adapter_read fetch=%s adapter=%s outcome=%s",
                self._fetch_id,
                adapter.name,
                read_outcome,
            )
            if document is not None:
                return ToolResult(
                    output=document.content,
                    metadata={
                        **metadata,
                        "browser_fetch": True,
                        "login_adapter": adapter.name,
                        "extracted_document": document.as_dict(),
                    },
                )
        if _page_url(page) != shown_url:
            # The adapter's read moved the page; show the requested one again.
            await page.goto(url, wait_until=browser._wait_until)
            blocked = await self._pass_gates(
                session, url, check_status=True, deadline=deadline, metadata=metadata
            )
            self._log_gates("after_adapter_read", session, blocked, metadata)
            if blocked is not None:
                return blocked
        final_url = _page_url(page) or url
        content, extracted = await browser._extract(
            session,
            output_format=output_format,
            url=final_url,
            requested_url=url,
            options=self._options,
        )
        metadata.update(extracted)
        document = extracted.get("extracted_document")
        block_signal = document.get("browser_block_signal") if isinstance(document, dict) else None
        if isinstance(block_signal, str) and block_signal:
            return ToolResult(
                output=(
                    "Browser fetch loaded a blocked or provider-generated error page "
                    f"({block_signal}, {browser.mode})."
                ),
                is_error=True,
                metadata={**metadata, "browser_fetch": True, "browser_block_signal": block_signal},
            )
        return ToolResult(output=content, metadata={**metadata, "browser_fetch": True})

    async def _pass_gates(
        self,
        session: Any,
        url: str,
        *,
        check_status: bool,
        deadline: float,
        metadata: dict[str, Any],
    ) -> ToolResult | None:
        """Get past what the shown document puts before ``url``; an error when it cannot.

        In order: a security check is waited out; an HTTP error page is final
        unless a block status shows a captcha that may let the page through
        (``check_status=False`` skips this); the page hydrates, and the status
        is checked again because a shell may have navigated meanwhile; a
        captcha that is the page's content, or what an unresolved check shows,
        is solved through the browser fetch backend's solve. A comment or
        sign-up form captcha on a readable page is left alone, as in that backend.
        """
        browser = self._browser
        challenge = await browser._resolve_browser_challenge(
            session, requested_url=url, budget_seconds=browser._challenge_budget(deadline)
        )
        if challenge is not None:
            metadata["browser_challenge_attempted"] = True
            metadata["browser_challenge_resolved"] = challenge.passed
        challenge_failed = challenge is not None and not challenge.passed
        if check_status:
            navigation_error = await self._navigation_error(session, url, challenge, metadata)
            if navigation_error is not None:
                return navigation_error
        await self._wait_for_rendered_body(session.page, deadline)
        if check_status:
            navigation_error = await self._navigation_error(session, url, challenge, metadata)
            if navigation_error is not None:
                return navigation_error
        captcha = await detect_captcha(session)
        if captcha is not None and (
            challenge_failed or await captcha_is_main_content(session.page)
        ):
            return await browser._solve_blocking_captcha(
                session,
                captcha,
                url=url,
                solver=self._solver,
                deadline=deadline,
                metadata=metadata,
            )
        if challenge is not None and challenge_failed:
            return browser._challenge_error(challenge, url, metadata)
        return None

    def _log_gates(
        self, stage: str, session: Any, blocked: ToolResult | None, metadata: dict[str, Any]
    ) -> None:
        """One content-free line per gate pass: codes and the shown document's status."""
        challenge = (
            "none"
            if not metadata.get("browser_challenge_attempted")
            else "passed"
            if metadata.get("browser_challenge_resolved")
            else "unresolved"
        )
        logger.info(
            "web: session fetch gates fetch=%s stage=%s outcome=%s status=%s challenge=%s "
            "captcha=%s",
            self._fetch_id,
            stage,
            "passed" if blocked is None else _outcome_code(blocked),
            getattr(session, "navigation_status", None),
            challenge,
            _captcha_code(metadata),
        )

    async def _navigation_error(
        self,
        session: Any,
        url: str,
        challenge: ChallengeOutcome | None,
        metadata: dict[str, Any],
    ) -> ToolResult | None:
        """The error for the HTTP status of the document shown now, if it is one.

        A block status that shows a captcha is left to the captcha step, which
        may let the page through.
        """
        navigation_error = self._browser._navigation_http_error(
            session, requested_url=url, challenge_attempted=challenge is not None
        )
        if navigation_error is None or (
            getattr(session, "navigation_status", None) in _CHALLENGE_STATUSES
            and await detect_captcha(session) is not None
        ):
            return None
        navigation_error.metadata = {**(navigation_error.metadata or {}), **metadata}
        return navigation_error

    async def _wait_for_rendered_body(self, page: Any, deadline: float) -> None:
        """Let the page hydrate for at most half of the time left."""
        remaining = deadline - asyncio.get_running_loop().time()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(
                self._browser._wait_for_rendered_body(page), timeout=max(0.0, remaining / 2)
            )

    def _captcha_deadline(self, deadline: float) -> float:
        """``deadline`` (event-loop time) as ``time.monotonic``, less the read reserve."""
        remaining = max(0.0, deadline - asyncio.get_running_loop().time())
        return time.monotonic() + remaining - min(_READ_RESERVE_SECONDS, remaining / 2)

    async def _clear_captcha(
        self, session: Any, deadline: float, metadata: dict[str, Any]
    ) -> ToolResult | None:
        """Solve a captcha the page shows; a result when it stays in the way."""
        outcome = await solve_captcha(
            session,
            solver=self._solver,
            deadline=self._captcha_deadline(deadline),
            intensity=self._browser._input_intensity(session),
            info=None,
        )
        if outcome.provider is None:
            # No captcha was found (or detection ran out of time without finding one).
            return None
        metadata["browser_captcha"] = outcome.as_dict()
        if outcome.solved:
            return None
        return _error(
            f"The site shows a captcha ({outcome.provider}) that was not solved "
            f"({outcome.failure}); the fetch cannot continue ({self._browser.mode}).",
            "captcha_required",
            browser_fetch=True,
            browser_block_signal=f"captcha:{outcome.provider}",
            **metadata,
        )

    async def _ensure_logged_in(
        self, session: Any, adapter: LoginAdapter, deadline: float, metadata: dict[str, Any]
    ) -> ToolResult | None:
        """Log the profile in unless it already is; a result when that fails."""
        page = session.page
        if await adapter.is_logged_in(page):
            metadata["login"] = {"adapter": adapter.name, "performed": False}
            logger.info(
                "web: session fetch login fetch=%s adapter=%s needed=False",
                self._fetch_id,
                adapter.name,
            )
            return None
        outcome = await self._attempt_login(session, adapter)
        first_code = outcome.code.value
        if outcome.code is LoginOutcomeCode.CAPTCHA:
            # One solve, then one more attempt; the form starts over after a captcha.
            failure = await self._clear_captcha(session, deadline, metadata)
            if failure is None and metadata.get("browser_captcha"):
                outcome = await self._attempt_login(session, adapter)
        metadata["login"] = {
            "adapter": adapter.name,
            "performed": True,
            "outcome": outcome.code.value,
        }
        logger.info(
            "web: session fetch login fetch=%s adapter=%s needed=True first=%s outcome=%s "
            "captcha=%s",
            self._fetch_id,
            adapter.name,
            first_code,
            outcome.code.value,
            _captcha_code(metadata),
        )
        if outcome.ok:
            return None
        host = urlparse(str(getattr(page, "url", "") or "")).hostname or adapter.name
        return _error(
            f"Login to {host} did not succeed ({outcome.code.value}): {outcome.detail}",
            f"login_{outcome.code.value}",
            browser_fetch=True,
            **metadata,
        )

    async def _attempt_login(self, session: Any, adapter: LoginAdapter) -> LoginOutcome:
        login = self._login or {}
        totp = login.get("totp")
        totp_binding = login.get("totp_binding")
        return await adapter.login(
            session.page,
            username=str(login.get("username") or ""),
            password=str(login.get("password") or ""),
            totp=totp if isinstance(totp, str) and totp else None,
            binding=login.get("binding") or {},
            totp_binding=totp_binding if isinstance(totp_binding, dict) else None,
            intensity=self._browser._input_intensity(session),
            timing=self._timing,
        )
