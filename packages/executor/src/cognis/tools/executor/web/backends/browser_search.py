"""Web search through the executor's real browser.

Plain HTTP scraping of search engines is routinely blocked from residential and
datacenter addresses alike, while the executor's patchright Chrome is not. This
backend drives that browser against public result pages:

* Engines run in a configured order with ``parallel`` of them at a time; an
  engine that fails (captcha, consent, timeout, empty page) is replaced by the
  next one. Results are merged with reciprocal-rank fusion and deduplicated by
  normalized URL.
* Each (user, engine) pair has one persistent browser profile and one warm
  session that is reused between calls (navigation only) until the manager's
  idle reaper closes it. The sessions are owned by a backend scope per user,
  not by the calling execution, so they survive across tool calls. A user has
  at most ``max_sessions_per_user`` of them open at once.
* An engine that shows a captcha or rate limit first gets it solved with the
  call's captcha solver (one solve at a time per search); one it cannot pass
  cools down for about ``captcha_cooldown_seconds``.
* Each engine is paced to at least ``min_interval_seconds`` between page loads.
* ``HumanTiming`` makes that traffic look like a person: pacing gaps, cooldowns
  and idle closes vary, and each result page gets a short look and a light
  scroll before it is read.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import time
from collections.abc import Callable, Coroutine, Sequence
from contextlib import suppress
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote_plus, urlsplit

from cognis.models.tool import ToolResult
from cognis.tools.executor.browser import humanizer
from cognis.tools.executor.browser.captcha import (
    CAPTCHA_SOLVER_OPTION,
    CaptchaSolverCallable,
    solve_captcha,
)
from cognis.tools.executor.browser.human_timing import HumanTiming, intensity_from_metadata
from cognis.tools.executor.browser.manager import (
    BROWSER_MANAGER_KEY,
    BrowserLifecycleError,
    BrowserManager,
    BrowserSessionOwner,
)
from cognis.tools.executor.browser.site_policy import SitePacingError
from cognis.tools.executor.web.backends import serp
from cognis.tools.executor.web.backends.formatting import build_search_tool_result
from cognis.tools.executor.web.backends.search_intent import (
    domain_allowed,
    intent_metadata,
    result_type,
    search_mode,
)

logger = logging.getLogger(__name__)

ENGINES: tuple[str, ...] = ("google", "duckduckgo", "brave", "startpage")
DEFAULT_ENGINES: tuple[str, ...] = ENGINES
DEFAULT_PARALLEL = 2
DEFAULT_MAX_SESSIONS_PER_USER = 4
DEFAULT_TIMEOUT_SECONDS = 30.0
SESSION_IDLE_SECONDS = 900.0
CAPTCHA_COOLDOWN_SECONDS = 30 * 60.0
MIN_INTERVAL_SECONDS = 3.0
_RRF_K = 60
# Keep this much of the budget for parsing and resolving links after the
# humanized look at a result page.
_READ_RESERVE_SECONDS = 1.5
# A light skim of a result page: a few wheel notches.
_SKIM_NOTCHES = (2, 4)
_SKIM_NOTCH_PIXELS = (90.0, 140.0)
# Leave room to build the result after the last engine finished.
_DEADLINE_MARGIN_SECONDS = 0.3
_RESULTS_WAIT_SECONDS = 3.0
_GOOGLE_RESOLVE_SECONDS = 4.0
# Text of the RuntimeError BrowserManager.open_session raises when
# wait_for_slot=False finds the session pool full.
_POOL_FULL_MESSAGE = "Browser session limit exceeded"

# Engines whose result pages carry usable links for a search mode. Brave cloaks
# web result links behind script-resolved tokens, so it serves news only.
_ENGINE_MODES: dict[str, frozenset[str]] = {
    "google": frozenset({"web", "news"}),
    "duckduckgo": frozenset({"web"}),
    "brave": frozenset({"news"}),
    "startpage": frozenset({"web"}),
}
_GOOGLE_TIME = {"day": "d", "week": "w", "month": "m", "year": "y"}
_DUCKDUCKGO_TIME = {"day": "d", "week": "w", "month": "m", "year": "y"}
_BRAVE_TIME = {"day": "pd", "week": "pw", "month": "pm", "year": "py"}
_STARTPAGE_TIME = {"day": "d", "week": "w", "month": "m", "year": "y"}
_RESULT_SELECTORS = {
    "google": "#rso, #search",
    "duckduckgo": ".result, .no-results",
    "brave": '[data-type="web"], [data-type="news"]',
    "startpage": ".w-gl .result, div.result",
}
_PARSERS: dict[str, Callable[[str, str], list[serp.SerpResult]]] = {
    "google": serp.parse_google,
    "duckduckgo": serp.parse_duckduckgo,
    "brave": serp.parse_brave,
    "startpage": serp.parse_startpage,
}
_CONSENT_LABELS = {
    "accept": ("Accept all", "I agree", "Accept"),
    "reject": ("Reject all", "Reject"),
}


@dataclass(frozen=True)
class SearchQuery:
    """Provider-neutral search request derived from tool options."""

    text: str
    num_results: int
    mode: str
    time_range: str | None
    include_domains: tuple[str, ...] = ()
    exclude_domains: tuple[str, ...] = ()


class _EngineCoolingDown(Exception):
    """The engine entered captcha cooldown while this call waited to navigate."""


class _UserSessionLimit(Exception):
    """The user already has ``max_sessions_per_user`` search sessions open."""


@dataclass
class _EngineOutcome:
    engine: str
    results: list[serp.SerpResult] = field(default_factory=list)
    failure: str | None = None
    elapsed_ms: int = 0


@dataclass
class _SearchCaptcha:
    """The calling tool's captcha solver for one search.

    The controller answers one request per tool call at a time, so engines
    running in parallel take turns. ``outcomes`` holds each engine's result.
    """

    solver: CaptchaSolverCallable
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    outcomes: dict[str, dict[str, Any]] = field(default_factory=dict)


def build_engine_url(engine: str, query: SearchQuery) -> str:
    """Return the result page URL for ``query`` on ``engine``."""
    text = _engine_query_text(engine, query)
    q = quote_plus(text)
    if engine == "google":
        url = f"https://www.google.com/search?q={q}&hl=en&num={max(10, query.num_results)}"
        if query.mode == "news":
            url += "&tbm=nws"
        if query.time_range:
            url += f"&tbs=qdr:{_GOOGLE_TIME[query.time_range]}"
        return url
    if engine == "duckduckgo":
        url = f"https://html.duckduckgo.com/html/?q={q}"
        if query.time_range:
            url += f"&df={_DUCKDUCKGO_TIME[query.time_range]}"
        return url
    if engine == "brave":
        if query.mode == "news":
            url = f"https://search.brave.com/news?q={q}"
        else:
            url = f"https://search.brave.com/search?q={q}&source=web"
        if query.time_range:
            url += f"&tf={_BRAVE_TIME[query.time_range]}"
        return url
    if engine == "startpage":
        url = f"https://www.startpage.com/do/search?q={q}"
        if query.time_range:
            url += f"&with_date={_STARTPAGE_TIME[query.time_range]}"
        return url
    raise ValueError(f"Unknown browser search engine: {engine}")


def _engine_query_text(engine: str, query: SearchQuery) -> str:
    parts = [query.text.strip()]
    include = list(query.include_domains)
    # DuckDuckGo's HTML endpoint does not apply OR across site: operators, so it
    # searches the first domain only; results are domain-filtered afterwards.
    if engine == "duckduckgo":
        include = include[:1]
    if len(include) == 1:
        parts.append(f"site:{include[0]}")
    elif include:
        parts.append("(" + " OR ".join(f"site:{domain}" for domain in include) + ")")
    parts.extend(f"-site:{domain}" for domain in query.exclude_domains)
    return " ".join(part for part in parts if part)


def engine_supports(engine: str, query: SearchQuery) -> bool:
    """Return whether ``engine`` can serve the query's search mode."""
    return query.mode in _ENGINE_MODES.get(engine, frozenset())


def merge_results(
    outcomes: Sequence[tuple[str, list[serp.SerpResult]]],
    *,
    limit: int,
) -> list[dict[str, object]]:
    """Merge per-engine rankings with reciprocal-rank fusion, deduplicated by URL."""
    merged: dict[str, dict[str, Any]] = {}
    order: list[str] = []
    for engine_index, (engine, results) in enumerate(outcomes):
        # Each engine votes once per URL, with its best rank; two redirect
        # links to one destination are not independent votes.
        counted: set[str] = set()
        for result in sorted(results, key=lambda item: item.rank):
            key = serp.normalized_url_key(result.url)
            if key in counted:
                continue
            counted.add(key)
            score = 1.0 / (_RRF_K + result.rank)
            entry = merged.get(key)
            if entry is None:
                merged[key] = {
                    "score": score,
                    "best": (result.rank, engine_index),
                    "title": result.title,
                    "url": result.url,
                    "snippet": result.snippet,
                    "published_date": result.published,
                    "engines": [engine],
                }
                order.append(key)
                continue
            entry["score"] += score
            if engine not in entry["engines"]:
                entry["engines"].append(engine)
            if not entry["snippet"] and result.snippet:
                entry["snippet"] = result.snippet
            if not entry["published_date"] and result.published:
                entry["published_date"] = result.published
            if (result.rank, engine_index) < entry["best"]:
                entry["best"] = (result.rank, engine_index)
    ranked = sorted(order, key=lambda key: (-merged[key]["score"], merged[key]["best"]))
    output: list[dict[str, object]] = []
    for key in ranked[:limit]:
        entry = merged[key]
        engines = list(entry["engines"])
        item: dict[str, object] = {
            "title": entry["title"],
            "url": entry["url"],
            "snippet": entry["snippet"],
            "engine": ", ".join(engines),
            "engines": engines,
            "provider_score": round(float(entry["score"]), 6),
        }
        if entry["published_date"]:
            item["published_date"] = entry["published_date"]
        output.append(item)
    return output


class BrowserSearchBackend:
    """Implements ``WebSearchBackend`` with the executor BrowserManager."""

    backend_name = "browser"

    def __init__(
        self,
        manager: BrowserManager,
        *,
        engines: Sequence[str] = DEFAULT_ENGINES,
        parallel: int = DEFAULT_PARALLEL,
        max_sessions_per_user: int = DEFAULT_MAX_SESSIONS_PER_USER,
        headed: bool | None = None,
        session_idle_seconds: float = SESSION_IDLE_SECONDS,
        captcha_cooldown_seconds: float = CAPTCHA_COOLDOWN_SECONDS,
        min_interval_seconds: float = MIN_INTERVAL_SECONDS,
        timing: HumanTiming | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._manager = manager
        self.configure(
            engines=engines,
            parallel=parallel,
            max_sessions_per_user=max_sessions_per_user,
            headed=bool(manager.headed_allowed) if headed is None else headed,
            session_idle_seconds=session_idle_seconds,
            captcha_cooldown_seconds=captcha_cooldown_seconds,
            min_interval_seconds=min_interval_seconds,
            timing=timing or HumanTiming(),
        )
        self._clock = clock
        self._session_locks: dict[str, asyncio.Lock] = {}
        # Per user: serializes the session-count check with reserving a slot.
        self._user_locks: dict[str, asyncio.Lock] = {}
        # Per user: search sessions whose open has started and not settled.
        self._user_opens: dict[str, set[str]] = {}
        self._pace_lock = asyncio.Lock()
        self._next_load_at: dict[str, float] = {}
        self._cooldown_until: dict[str, float] = {}
        self._background: set[asyncio.Task[Any]] = set()
        # Manager lookups, opens and closes still running, by session id;
        # see _lifecycle.
        self._inflight: dict[str, asyncio.Task[Any]] = {}
        # Sessions whose latest open found the browser pool full and has not
        # produced a session yet.
        self._waiting_for_slot: set[str] = set()

    def configure(
        self,
        *,
        engines: Sequence[str],
        parallel: int,
        max_sessions_per_user: int,
        headed: bool,
        session_idle_seconds: float,
        captcha_cooldown_seconds: float,
        min_interval_seconds: float,
        timing: HumanTiming,
    ) -> None:
        """Apply settings. Cooldowns, pacing, locks and open reservations are kept.

        Searches already running read the new values from their next step on.
        """
        self.engines = tuple(engines)
        self.parallel = max(1, int(parallel))
        self.max_sessions_per_user = max(1, int(max_sessions_per_user))
        self._headed = bool(headed)
        self.session_idle_seconds = session_idle_seconds
        self.captcha_cooldown_seconds = captcha_cooldown_seconds
        self.min_interval_seconds = min_interval_seconds
        self.timing = timing

    @property
    def manager(self) -> BrowserManager:
        return self._manager

    @property
    def mode(self) -> str:
        return "headed" if self._headed else "headless"

    def cooldown_remaining(self, engine: str) -> float:
        """Return seconds left in ``engine``'s captcha cooldown, or 0."""
        return max(0.0, self._cooldown_until.get(engine, 0.0) - self._clock())

    async def search(
        self,
        query: str,
        *,
        num_results: int = 8,
        options: dict[str, Any] | None = None,
    ) -> ToolResult:
        """Search the configured engines in the executor browser."""
        opts = options or {}
        if not query or not query.strip():
            return ToolResult(output="No search query provided.", is_error=True)
        mode = search_mode(opts)
        base_metadata: dict[str, object] = {
            "backend": "browser",
            "provider": "browser",
            "browser_fetch_mode": self.mode,
        }
        if mode not in {"web", "news"}:
            return ToolResult(
                output=f"Search mode '{mode}' is not supported by browser search.",
                is_error=True,
                metadata={**base_metadata, "failure_category": "unsupported_mode"},
            )
        time_range = str(opts.get("time_range") or "any").lower()
        request = SearchQuery(
            text=query,
            num_results=max(1, int(num_results)),
            mode=mode,
            time_range=time_range if time_range in _GOOGLE_TIME else None,
            include_domains=_domains(opts.get("include_domains")),
            exclude_domains=_domains(opts.get("exclude_domains")),
        )
        budget = _timeout_budget(opts.get("timeout"))
        if budget <= 0:
            return ToolResult(
                output="Browser search has no time budget left.",
                is_error=True,
                metadata={**base_metadata, "failure_category": "timeout"},
            )
        hard_deadline = self._clock() + budget
        # Engines stop a little early so cancellation and result building fit
        # inside the caller's budget.
        deadline = hard_deadline - min(_DEADLINE_MARGIN_SECONDS, budget * 0.1)
        user_email, digest = _user_identity(opts)
        solver = opts.get(CAPTCHA_SOLVER_OPTION)
        captcha = _SearchCaptcha(solver) if callable(solver) else None

        failures: dict[str, str] = {}
        queue: list[str] = []
        for engine in self.engines:
            if not engine_supports(engine, request):
                continue
            if self.cooldown_remaining(engine) > 0:
                failures[engine] = "cooldown"
                continue
            queue.append(engine)
        attempted: list[str] = []
        succeeded: list[str] = []
        latency_ms: dict[str, int] = {}
        collected: dict[str, list[serp.SerpResult]] = {}
        running: dict[asyncio.Task[_EngineOutcome], str] = {}

        def start_next() -> None:
            while queue and len(succeeded) + len(running) < self.parallel:
                engine = queue.pop(0)
                attempted.append(engine)
                task = asyncio.create_task(
                    self._run_engine(
                        engine,
                        request,
                        user_email=user_email,
                        digest=digest,
                        deadline=deadline,
                        captcha=captcha,
                    )
                )
                running[task] = engine

        start_next()
        try:
            while running:
                remaining = deadline - self._clock()
                if remaining <= 0:
                    break
                done, _pending = await asyncio.wait(
                    running, timeout=remaining, return_when=asyncio.FIRST_COMPLETED
                )
                if not done:
                    break
                for task in done:
                    engine = running.pop(task)
                    outcome = task.result()
                    latency_ms[engine] = outcome.elapsed_ms
                    if outcome.failure is None:
                        succeeded.append(engine)
                        collected[engine] = outcome.results
                    else:
                        failures[engine] = outcome.failure
                start_next()
        finally:
            for task, engine in running.items():
                task.cancel()
                failures[engine] = self._timeout_category(engine, digest)
            if running:
                # Browser cleanup after cancellation (closing a navigation,
                # terminating a bootstrap Chrome) can take seconds; give it
                # only what is left of the budget and let it finish detached.
                grace = max(0.0, hard_deadline - self._clock())
                still_running = set(running)
                if grace > 0:
                    _done, still_running = await asyncio.wait(running, timeout=grace)
                for task in still_running:
                    self._detach(task)

        merged = merge_results(
            [(engine, collected[engine]) for engine in self.engines if engine in collected],
            limit=request.num_results,
        )
        metadata: dict[str, object] = {
            **base_metadata,
            **intent_metadata(
                requested_mode=mode,
                effective_mode=mode,
                preferred_result_type=result_type(opts),
                native_mode_support=True,
            ),
            "requested_time_range": time_range,
            "search_engines_attempted": attempted,
            "search_engines_succeeded": succeeded,
            "search_engine_failures": dict(failures),
            "search_engine_latency_ms": latency_ms,
        }
        if captcha is not None and captcha.outcomes:
            metadata["search_engine_captcha"] = dict(captcha.outcomes)
        # An engine that answered with an empty result page is a valid "no
        # results"; the search fails only when no engine answered at all.
        answered = bool(succeeded) or "parse_empty" in failures.values()
        if not answered:
            if not failures:
                return ToolResult(
                    output=f"No browser search engine supports search mode '{mode}'.",
                    is_error=True,
                    metadata={**metadata, "failure_category": "unsupported_mode"},
                )
            summary = ", ".join(f"{engine} {category}" for engine, category in failures.items())
            return ToolResult(
                output=f"Browser search failed on every engine ({summary}).",
                is_error=True,
                metadata={**metadata, "failure_category": "all_engines_failed"},
            )
        if len(succeeded) < self.parallel and failures:
            metadata["search_degraded"] = True
            metadata["engine_failures"] = [
                {"engine": engine, "reason": category} for engine, category in failures.items()
            ]
        return build_search_tool_result(answer=None, results=merged, metadata=metadata)

    async def _run_engine(
        self,
        engine: str,
        query: SearchQuery,
        *,
        user_email: str,
        digest: str,
        deadline: float,
        captcha: _SearchCaptcha | None = None,
    ) -> _EngineOutcome:
        started = self._clock()
        outcome = _EngineOutcome(engine=engine)
        try:
            outcome.results, outcome.failure = await self._search_engine(
                engine,
                query,
                user_email=user_email,
                digest=digest,
                deadline=deadline,
                captcha=captcha,
            )
        except _EngineCoolingDown:
            outcome.failure = "cooldown"
        except _UserSessionLimit:
            outcome.failure = "session_limit"
        except SitePacingError:
            outcome.failure = "site_paced"
        except TimeoutError:
            outcome.failure = self._timeout_category(engine, digest)
        except Exception as exc:
            logger.warning(
                "web: browser search engine failed (engine=%s, error=%s, mode=%s)",
                engine,
                type(exc).__name__,
                self.mode,
            )
            outcome.failure = "browser_error"
        outcome.elapsed_ms = int((self._clock() - started) * 1000)
        if outcome.failure in {"captcha", "rate_limited"}:
            cooldown = self.timing.interval("cooldown", self.captcha_cooldown_seconds)
            self._cooldown_until[engine] = self._clock() + cooldown
            logger.info(
                "web: browser search engine cooling down (engine=%s, reason=%s, seconds=%d)",
                engine,
                outcome.failure,
                int(cooldown),
            )
        return outcome

    async def _search_engine(
        self,
        engine: str,
        query: SearchQuery,
        *,
        user_email: str,
        digest: str,
        deadline: float,
        captcha: _SearchCaptcha | None = None,
    ) -> tuple[list[serp.SerpResult], str | None]:
        session_id = _session_id(engine, digest)
        owner = BrowserSessionOwner(
            execution_scope_id=f"web-search-{digest}", user_email=user_email
        )
        url = build_engine_url(engine, query)
        lock = self._session_locks.setdefault(session_id, asyncio.Lock())
        await asyncio.wait_for(lock.acquire(), timeout=_remaining(deadline, self._clock))
        try:
            # A call queued behind one that hit a captcha must not navigate.
            if self.cooldown_remaining(engine) > 0:
                return [], "cooldown"
            session = await self._session_for(session_id, owner=owner, deadline=deadline)
            try:
                await self._navigate(engine, session_id, session, url, deadline=deadline)
            except (TimeoutError, _EngineCoolingDown, SitePacingError):
                raise
            except Exception:
                if deadline - self._clock() <= 0:
                    raise TimeoutError from None
                if not session.page.is_closed():
                    raise
                # The warm session's browser died. Close it, then continue on
                # a fresh session with the same profile.
                await self._lifecycle(
                    session_id,
                    lambda: self._manager.close_session(session_id, owner=owner),
                    deadline=deadline,
                )
                session = await self._session_for(session_id, owner=owner, deadline=deadline)
                await self._navigate(engine, session_id, session, url, deadline=deadline)
            html, page_url, block = await self._read_page(engine, session, url, deadline=deadline)
            if block == "consent":
                # A fresh profile sees the consent interstitial once; the
                # decision persists in the profile's cookies.
                if not await self._answer_consent(session.page, url, deadline=deadline):
                    return [], "consent_failed"
                await self._navigate(engine, session_id, session, url, deadline=deadline)
                html, page_url, block = await self._read_page(
                    engine, session, url, deadline=deadline
                )
            if block in {"captcha", "rate_limited"} and await self._try_solve_captcha(
                session, engine, captcha=captcha, deadline=deadline
            ):
                html, page_url, block = await self._read_page(
                    engine, session, url, deadline=deadline
                )
            if block == "consent":
                return [], "consent_failed"
            if block is not None:
                return [], block
            status = getattr(session, "navigation_status", None)
            if isinstance(status, int) and status >= 400:
                return [], "http_error"
            results = _PARSERS[engine](html, page_url)
            if engine == "google" and results:
                resolved = await self._resolve_google_links(session, results, deadline=deadline)
                if not resolved:
                    return [], "redirect_failed"
                results = resolved
            if query.include_domains or query.exclude_domains:
                domain_options = {
                    "include_domains": list(query.include_domains),
                    "exclude_domains": list(query.exclude_domains),
                }
                results = [item for item in results if domain_allowed(item.url, domain_options)]
            if not results:
                return [], "parse_empty"
            return results, None
        finally:
            pending = self._inflight.get(session_id)
            if pending is not None and not pending.done():
                # This call stopped waiting for an open or close that keeps
                # running; the next search for this profile waits until it
                # settles instead of racing it.
                pending.add_done_callback(lambda _done: lock.release())
            else:
                lock.release()

    def _timeout_category(self, engine: str, digest: str) -> str:
        """Classify an engine that ran out of time: waiting for a pool slot or not."""
        return "pool_busy" if _session_id(engine, digest) in self._waiting_for_slot else "timeout"

    def _detach(self, task: asyncio.Task[Any]) -> None:
        """Keep a reference to background work until it finishes."""
        self._background.add(task)

        def _forget(done: asyncio.Task[Any]) -> None:
            self._background.discard(done)
            if not done.cancelled() and done.exception() is not None:
                logger.debug(
                    "web: browser search background task failed (error=%s)",
                    type(done.exception()).__name__,
                )

        task.add_done_callback(_forget)

    async def _read_page(
        self,
        engine: str,
        session: Any,
        url: str,
        *,
        deadline: float,
    ) -> tuple[str, str, str | None]:
        """Return the page HTML, its URL, and any block classification."""
        page = session.page
        wait_seconds = max(0.1, min(_RESULTS_WAIT_SECONDS, deadline - self._clock()))
        with suppress(Exception):
            await page.wait_for_selector(
                _RESULT_SELECTORS[engine], timeout=int(wait_seconds * 1000)
            )
        await self._look_at(session, deadline=deadline)
        html = await page.content()
        page_url = str(getattr(page, "url", "") or url)
        status = getattr(session, "navigation_status", None)
        return html, page_url, serp.detect_block(engine, page_url, html, status)

    async def _look_at(self, session: Any, *, deadline: float) -> None:
        """Look at a loaded result page like a person: a short dwell, then a light skim.

        Leaves ``_READ_RESERVE_SECONDS`` of the budget for reading the page.
        """
        budget = deadline - self._clock() - _READ_RESERVE_SECONDS
        if not self.timing.enabled or budget <= 0:
            return
        await self.timing.pause("dwell_before_read", limit=budget)
        budget = deadline - self._clock() - _READ_RESERVE_SECONDS
        if budget <= 0:
            return
        try:
            await asyncio.wait_for(self._skim(session), timeout=budget)
        except Exception as exc:
            # The skim only shapes the traffic; the page is read either way.
            logger.debug("web: browser search skim skipped (error=%s)", type(exc).__name__)

    async def _skim(self, session: Any) -> None:
        """Move the pointer onto the results and scroll a few wheel notches."""
        page = session.page
        rng = self.timing.rng
        intensity = self._input_intensity(session)
        viewport = getattr(page, "viewport_size", None) or {"width": 1280, "height": 800}
        point = (
            viewport["width"] * rng.uniform(0.3, 0.6),
            viewport["height"] * rng.uniform(0.35, 0.65),
        )
        async with session.input_lock:
            await humanizer.humanize_move(
                page, session.pointer_position, point, intensity=intensity
            )
            session.pointer_position = point
            for _ in range(rng.randint(*_SKIM_NOTCHES)):
                await page.mouse.wheel(0, rng.uniform(*_SKIM_NOTCH_PIXELS))
                await humanizer.humanize_pause(intensity)

    def _input_intensity(self, session: Any) -> str:
        """The executor's input humanizer intensity for this session, ``off`` when disabled."""
        settings = getattr(session, "browser_settings", None)
        humanize = bool(getattr(settings, "humanize_input", False))
        return str(getattr(self._manager, "humanize_intensity", "off")) if humanize else "off"

    async def _try_solve_captcha(
        self,
        session: Any,
        engine: str,
        *,
        captcha: _SearchCaptcha | None,
        deadline: float,
    ) -> bool:
        """Solve the engine's captcha with the call's solver; ``True`` once it passed.

        The solve leaves time to read the page again, so a gate that still
        blocks is classified (and cools the engine down) before the search's
        deadline. Without a solver the engine is left to its cooldown.
        """
        if captcha is None:
            return False
        async with captcha.lock:
            budget = deadline - self._clock() - _RESULTS_WAIT_SECONDS - _READ_RESERVE_SECONDS
            if budget <= 0:
                return False
            outcome = await solve_captcha(
                session,
                solver=captcha.solver,
                deadline=time.monotonic() + budget,
                intensity=self._input_intensity(session),
            )
        captcha.outcomes[engine] = outcome.as_dict()
        logger.info(
            "web: browser search captcha (engine=%s, solved=%s, rounds=%d, failure=%s)",
            engine,
            outcome.solved,
            outcome.rounds,
            outcome.failure,
        )
        return outcome.solved

    async def _lifecycle(
        self,
        session_id: str,
        operation: Callable[[], Coroutine[Any, Any, Any]],
        *,
        deadline: float,
    ) -> Any:
        """Run a manager session lookup, open or close without cancelling it.

        A cancelled BrowserManager open tears down what it built before the
        cancellation propagates, which can take a while. The operation runs as
        its own task, so the caller's deadline stops only the wait and a search
        never runs past its budget. ``_search_engine`` keeps the session's
        lock until the task settles.
        """
        remaining = _remaining(deadline, self._clock)
        task = asyncio.create_task(operation())
        self._inflight[session_id] = task

        def _settled(done: asyncio.Task[Any]) -> None:
            if self._inflight.get(session_id) is done:
                del self._inflight[session_id]

        task.add_done_callback(_settled)
        self._detach(task)
        return await asyncio.wait_for(asyncio.shield(task), timeout=remaining)

    async def _session_for(
        self,
        session_id: str,
        *,
        owner: BrowserSessionOwner,
        deadline: float,
    ) -> Any:
        """Return the warm session, or open a new one on ``about:blank``.

        A user has at most one session per engine; the manager closes it after
        ``session_idle_seconds`` without use. Navigation is separate
        (``_navigate``) so site admission, cooldown and pacing apply right
        before the result page loads, after any wait for a slot or a launch.
        """
        # The caller holds this session's lock and earlier work on it has
        # settled, so a pool-wait mark left by an earlier search is stale.
        self._waiting_for_slot.discard(session_id)
        try:
            return await self._lifecycle(
                session_id,
                lambda: self._manager.get_live_session(session_id, owner=owner),
                deadline=deadline,
            )
        except BrowserLifecycleError:
            pass  # Not open yet, or closed by the manager's idle reaper.
        return await self._lifecycle(
            session_id,
            lambda: self._open_new(session_id, owner=owner, deadline=deadline),
            deadline=deadline,
        )

    async def _open_new(
        self,
        session_id: str,
        *,
        owner: BrowserSessionOwner,
        deadline: float,
    ) -> Any:
        user = owner.execution_scope_id
        async with self._user_locks.setdefault(user, asyncio.Lock()):
            # Count the user's open search sessions (including ones still
            # closing) and opens in progress before taking another one.
            listed = await self._manager.list_sessions(owner=owner)
            pending = self._user_opens.setdefault(user, set())
            others = ({str(item["session_id"]) for item in listed} | pending) - {session_id}
            if len(others) >= self.max_sessions_per_user:
                raise _UserSessionLimit
            pending.add(session_id)
        try:
            return await self._open_reserved(session_id, owner=owner, deadline=deadline)
        finally:
            self._user_opens[user].discard(session_id)

    async def _open_reserved(
        self,
        session_id: str,
        *,
        owner: BrowserSessionOwner,
        deadline: float,
    ) -> Any:
        remaining = _remaining(deadline, self._clock)
        options: dict[str, Any] = {
            "session_id": session_id,
            "url": "about:blank",
            "headless": not self._headed,
            "profile_mode": "persistent_local",
            "profile_id": session_id,
            "lifecycle": "ephemeral",
            # The manager closes the session after this much idle time; it
            # varies per session so warm sessions do not all close in step.
            "session_idle_seconds": self.timing.interval("idle_close", self.session_idle_seconds),
            "navigation_timeout_seconds": remaining,
            "wait_until": "domcontentloaded",
            "network_idle_after_dom_seconds": 0,
            # Consent is answered per engine here, so the generic init bundle
            # cannot click unrelated policy links.
            "browser_settings": {"auto_consent": "off"},
            "owner": owner,
        }
        try:
            return await self._manager.open_session(wait_for_slot=False, **options)
        except RuntimeError as exc:
            # The manager signals a full pool with this plain RuntimeError
            # (BrowserManager._reserve_open_slot); there is no dedicated type.
            if str(exc) != _POOL_FULL_MESSAGE:
                raise
        # Wait for a slot; search never closes other sessions to make room.
        # The wait takes at most half of the remaining budget, so engines
        # queued behind this one (which may have warm sessions) still get
        # time. The mark stays until a session opens, so running out of time
        # here reports pool_busy however the caller's timeout and this open's
        # own timeout race.
        self._waiting_for_slot.add(session_id)
        remaining = _remaining(deadline, self._clock)
        options["navigation_timeout_seconds"] = remaining
        session = await self._manager.open_session(
            wait_for_slot=True, wait_timeout_seconds=remaining / 2, **options
        )
        self._waiting_for_slot.discard(session_id)
        return session

    async def _navigate(
        self,
        engine: str,
        session_id: str,
        session: Any,
        url: str,
        *,
        deadline: float,
    ) -> None:
        """Load the result page once the site policy, cooldown and pacing allow it.

        The executor's site guard admits the action the way
        ``BrowserManager.open_session`` does; the engine's cooldown and pacing
        are checked last, right before the page loads.
        """
        guard = self._manager.site_guard
        await asyncio.wait_for(
            guard.before_action(
                url=url,
                session_id=session_id,
                holder_active=self._manager.session_active_on_site,
            ),
            timeout=_remaining(deadline, self._clock),
        )
        await self._manager.ensure_site_route(session, url)
        if self.cooldown_remaining(engine) > 0:
            raise _EngineCoolingDown
        await self._pace(engine, deadline)
        if self.cooldown_remaining(engine) > 0:
            raise _EngineCoolingDown
        try:
            response = await session.page.goto(
                url,
                wait_until="domcontentloaded",
                timeout=int(_remaining(deadline, self._clock) * 1000),
            )
        except Exception:
            refusal = guard.take_refusal(session_id)
            if refusal is not None:
                raise refusal from None
            raise
        self._manager.record_navigation_response(session, response, requested_url=url)

    async def _pace(self, engine: str, deadline: float) -> None:
        """Wait until ``engine`` may load its next page, then claim that load.

        The gap is measured from the actual start of the previous load, so a
        caller that woke late cannot let the next one load too soon.
        """
        while True:
            async with self._pace_lock:
                now = self._clock()
                ready_at = self._next_load_at.get(engine, 0.0)
                if now >= ready_at:
                    # A varying gap, never shorter than the configured minimum.
                    gap = self.timing.interval("between_queries", self.min_interval_seconds)
                    self._next_load_at[engine] = now + gap
                    return
            if ready_at >= deadline:
                raise TimeoutError
            await asyncio.sleep(ready_at - now)

    def _consent_disabled_for(self, url: str) -> bool:
        host = (urlsplit(url).hostname or "").lower()
        disabled = getattr(self._manager, "auto_consent_disabled_domains", None) or []
        return any(host == domain or host.endswith(f".{domain}") for domain in disabled)

    async def _answer_consent(self, page: Any, requested_url: str, *, deadline: float) -> bool:
        """Answer a consent interstitial with the executor's configured action only.

        The executor's per-domain opt-outs apply to the engine that was
        requested, the page that was redirected to, and the frame holding
        the button.
        """
        action = str(getattr(self._manager, "auto_consent", "off") or "off").lower()
        if action not in _CONSENT_LABELS:
            return False
        page_url = str(getattr(page, "url", "") or "")
        if self._consent_disabled_for(requested_url) or self._consent_disabled_for(page_url):
            return False
        for frame in [page, *getattr(page, "frames", [])]:
            if self._consent_disabled_for(str(getattr(frame, "url", "") or "")):
                continue
            for label in _CONSENT_LABELS[action]:
                if deadline - self._clock() <= 0:
                    return False
                try:
                    button = frame.get_by_role("button", name=label, exact=True)
                    if await button.count() and await button.first.is_visible():
                        await button.first.click(timeout=3000)
                        with suppress(Exception):
                            await page.wait_for_load_state("domcontentloaded", timeout=5000)
                        return True
                except Exception:
                    continue
        return False

    async def _resolve_google_links(
        self,
        session: Any,
        results: list[serp.SerpResult],
        *,
        deadline: float,
    ) -> list[serp.SerpResult]:
        """Follow Google's opaque ``/goto`` links to their destinations."""
        if not any(serp.is_google_redirect(item.url) for item in results):
            return results
        request = session.context.request
        timeout = max(0.1, min(_GOOGLE_RESOLVE_SECONDS, deadline - self._clock()))

        async def resolve(item: serp.SerpResult) -> serp.SerpResult | None:
            if not serp.is_google_redirect(item.url):
                return item
            response = None
            try:
                response = await request.get(
                    item.url,
                    max_redirects=0,
                    fail_on_status_code=False,
                    timeout=int(timeout * 1000),
                )
                location = response.headers.get("location")
                body = None if location else await response.text()
            except Exception:
                return None
            finally:
                # The request context keeps response bodies until disposed.
                if response is not None:
                    with suppress(Exception):
                        await response.dispose()
            target = serp.google_redirect_target(location, body)
            if target is None:
                return None
            return serp.SerpResult(
                title=item.title,
                url=target,
                snippet=item.snippet,
                published=item.published,
                engine=item.engine,
                rank=item.rank,
            )

        resolved = await asyncio.gather(*(resolve(item) for item in results))
        return [item for item in resolved if item is not None]


def _timeout_budget(value: Any) -> float:
    """Return the caller's remaining budget; only a missing value gets the default."""
    if value is None:
        return DEFAULT_TIMEOUT_SECONDS
    try:
        return float(value)
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT_SECONDS


def _domains(value: object) -> tuple[str, ...]:
    if not isinstance(value, list | tuple):
        return ()
    domains: list[str] = []
    for item in value:
        domain = str(item).strip().lower().removeprefix("www.")
        if domain and domain not in domains:
            domains.append(domain)
    return tuple(domains)


def _remaining(deadline: float, clock: Callable[[], float]) -> float:
    """Return the seconds left until ``deadline``; raise TimeoutError when none are."""
    remaining = deadline - clock()
    if remaining <= 0:
        raise TimeoutError
    return remaining


def _session_id(engine: str, digest: str) -> str:
    """Return the session and profile id of one user's search sessions on ``engine``."""
    return f"web-search-{engine}-{digest}"


def _user_identity(options: dict[str, Any]) -> tuple[str, str]:
    raw_owner = options.get("_browser_profile_owner")
    owner = raw_owner if isinstance(raw_owner, dict) else {}
    user_email = str(owner.get("user_email") or "anonymous").strip().lower() or "anonymous"
    return user_email, hashlib.sha256(user_email.encode()).hexdigest()[:24]


_backend: BrowserSearchBackend | None = None
_backend_key: tuple[Any, ...] | None = None


def get_browser_search_backend(metadata: dict[str, Any]) -> BrowserSearchBackend | None:
    """Return the cached browser search backend, or None without an enabled BrowserManager.

    Runtime metadata knobs (validated settings; a missing or unusable value
    takes its default, an out-of-range number is clamped):
    ``web_browser_search_engines``, ``web_browser_search_parallel``,
    ``web_browser_search_max_sessions_per_user``,
    ``web_browser_search_session_idle_seconds``,
    ``web_browser_search_min_interval_seconds``,
    ``web_browser_search_captcha_cooldown_seconds`` and
    ``web_browser_human_timing``.
    """
    global _backend, _backend_key  # noqa: PLW0603
    manager = metadata.get(BROWSER_MANAGER_KEY)
    if not isinstance(manager, BrowserManager) or not manager.enabled:
        return None
    engines = _configured_engines(metadata.get("web_browser_search_engines"))
    parallel = int(
        _clamped(metadata.get("web_browser_search_parallel"), DEFAULT_PARALLEL, 1, len(ENGINES))
    )
    max_sessions_per_user = int(
        _clamped(
            metadata.get("web_browser_search_max_sessions_per_user"),
            DEFAULT_MAX_SESSIONS_PER_USER,
            1,
            len(ENGINES),
        )
    )
    session_idle_seconds = _clamped(
        metadata.get("web_browser_search_session_idle_seconds"), SESSION_IDLE_SECONDS, 60, 86400
    )
    min_interval_seconds = _clamped(
        metadata.get("web_browser_search_min_interval_seconds"), MIN_INTERVAL_SECONDS, 0, 300
    )
    captcha_cooldown_seconds = _clamped(
        metadata.get("web_browser_search_captcha_cooldown_seconds"),
        CAPTCHA_COOLDOWN_SECONDS,
        0,
        86400,
    )
    intensity = intensity_from_metadata(metadata)
    headed = bool(manager.headed_allowed)
    key = (
        engines,
        parallel,
        max_sessions_per_user,
        session_idle_seconds,
        min_interval_seconds,
        captcha_cooldown_seconds,
        intensity,
        headed,
    )
    if _backend is None or _backend.manager is not manager:
        _backend = BrowserSearchBackend(manager)
        _backend_key = None
    if _backend_key != key:
        # One backend per manager: a settings change keeps its cooldowns,
        # pacing, session locks and open reservations.
        _backend.configure(
            engines=engines,
            parallel=parallel,
            max_sessions_per_user=max_sessions_per_user,
            headed=headed,
            session_idle_seconds=session_idle_seconds,
            captcha_cooldown_seconds=captcha_cooldown_seconds,
            min_interval_seconds=min_interval_seconds,
            timing=HumanTiming(intensity),
        )
        _backend_key = key
    return _backend


def _configured_engines(value: object) -> tuple[str, ...]:
    if not isinstance(value, list | tuple):
        return DEFAULT_ENGINES
    engines: list[str] = []
    for item in value:
        name = str(item).strip().lower()
        if name in ENGINES and name not in engines:
            engines.append(name)
    return tuple(engines) or DEFAULT_ENGINES


def _clamped(value: Any, default: float, low: float, high: float) -> float:
    """Return ``value`` as a number within ``[low, high]``, or ``default`` when unusable."""
    if value is None or isinstance(value, bool):
        return float(default)
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return float(default)
    if not math.isfinite(number):
        return float(default)
    return min(max(number, low), high)
