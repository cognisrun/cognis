"""web_search / web_fetch backend priority chain and fallback."""

from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import patch

import pytest

from cognis.models.tool import ToolResult
from cognis.tools.executor.browser.manager import BROWSER_MANAGER_KEY, BrowserManager
from cognis.tools.executor.web import handlers
from cognis.tools.executor.web.backends import fetch_backend_for, search_backend_for
from cognis.tools.executor.web.backends.formatting import build_search_tool_result


class _Context:
    def __init__(
        self,
        runtime_metadata: dict[str, Any],
        shared_runtime_metadata: dict[str, Any] | None = None,
    ) -> None:
        self.runtime_metadata = runtime_metadata
        self.shared_runtime_metadata = shared_runtime_metadata or {}
        self.execution_scope_id = "scope-1"


class _Search:
    def __init__(self, result: ToolResult | None = None, *, delay: float = 0.0) -> None:
        self.result = result or ToolResult(output="1. Result\n   https://example.com/")
        self.delay = delay
        self.calls: list[dict[str, Any]] = []

    async def search(
        self, query: str, *, num_results: int = 8, options: dict[str, Any] | None = None
    ) -> ToolResult:
        self.calls.append({"query": query, "options": dict(options or {})})
        if self.delay:
            await asyncio.sleep(self.delay)
        return ToolResult(
            output=self.result.output,
            is_error=self.result.is_error,
            metadata=dict(self.result.metadata or {}),
        )


def _search_backends(fakes: dict[str, _Search]):
    """Replace configured backends with fakes; unknown names keep the real availability rule."""

    def resolve(metadata: dict[str, Any], name: str) -> Any:
        if name in fakes:
            return fakes[name]
        return search_backend_for(metadata, name)

    return patch.object(handlers, "search_backend_for", side_effect=resolve)


_EMPTY = ToolResult(output="No search results found.", metadata={"returned_result_count": 0})


@pytest.mark.asyncio
async def test_search_uses_priority_order_and_reports_backend() -> None:
    searxng, direct = _Search(), _Search()
    ctx = _Context({"web_search_backends": ["searxng", "direct"]})

    with _search_backends({"searxng": searxng, "direct": direct}):
        result = await handlers.handle_web_search({"query": "q"}, ctx)

    assert not result.is_error
    assert len(searxng.calls) == 1
    assert direct.calls == []
    assert result.metadata["backend"] == "searxng"
    assert result.metadata["requested_backend"] is None
    assert result.metadata["backends_attempted"] == ["searxng"]
    assert result.metadata["fallback_reasons"] == {}


@pytest.mark.asyncio
async def test_search_requested_backend_runs_first() -> None:
    searxng, direct = _Search(), _Search()
    ctx = _Context({"web_search_backends": ["searxng", "direct"]})

    with _search_backends({"searxng": searxng, "direct": direct}):
        result = await handlers.handle_web_search({"query": "q", "backend": "direct"}, ctx)

    assert searxng.calls == []
    assert result.metadata["backend"] == "direct"
    assert result.metadata["requested_backend"] == "direct"


@pytest.mark.asyncio
async def test_search_skips_browser_without_browser_manager() -> None:
    direct = _Search()
    ctx = _Context({"web_search_backends": ["browser", "direct"]})

    with _search_backends({"direct": direct}):
        result = await handlers.handle_web_search({"query": "q", "backend": "browser"}, ctx)

    assert not result.is_error
    assert result.metadata["backend"] == "direct"
    assert result.metadata["requested_backend"] == "browser"
    assert result.metadata["backends_attempted"] == ["direct"]
    assert result.metadata["fallback_reasons"] == {"browser": "unavailable"}


@pytest.mark.asyncio
async def test_search_browser_gets_shared_manager_deadline_and_profile_owner() -> None:
    browser = _Search()
    manager = BrowserManager(enabled=True)
    ctx = _Context(
        {
            "web_search_backends": ["browser", "direct"],
            "runtime_access": {"user_email": "alice@example.com"},
        },
        shared_runtime_metadata={BROWSER_MANAGER_KEY: manager},
    )

    def resolve(metadata: dict[str, Any], name: str) -> Any:
        if name == "browser" and search_backend_for(metadata, name) is not None:
            return browser
        return None

    with patch.object(handlers, "search_backend_for", side_effect=resolve):
        result = await handlers.handle_web_search({"query": "q", "timeout": 20}, ctx)

    assert result.metadata["backend"] == "browser"
    options = browser.calls[0]["options"]
    # Half of the short 20 s budget stays reserved for direct, which follows browser.
    assert 9 <= options["timeout"] <= 10
    assert options["_browser_profile_owner"] == {
        "execution_scope_id": "scope-1",
        "user_email": "alice@example.com",
    }


@pytest.mark.asyncio
async def test_search_falls_back_on_error_and_empty() -> None:
    browser = _Search(ToolResult(output="captcha wall", is_error=True))
    searxng = _Search(_EMPTY)
    direct = _Search()
    ctx = _Context({"web_search_backends": ["browser", "searxng", "direct"]})

    with _search_backends({"browser": browser, "searxng": searxng, "direct": direct}):
        result = await handlers.handle_web_search({"query": "q"}, ctx)

    assert not result.is_error
    assert result.metadata["backend"] == "direct"
    assert result.metadata["backends_attempted"] == ["browser", "searxng", "direct"]
    assert result.metadata["fallback_reasons"] == {"browser": "error", "searxng": "empty"}


@pytest.mark.asyncio
async def test_search_all_failures_are_combined() -> None:
    searxng = _Search(ToolResult(output="SearXNG returned HTTP 502", is_error=True))
    direct = _Search(ToolResult(output="DDGS rate limited", is_error=True))
    ctx = _Context({"web_search_backends": ["browser", "searxng", "direct"]})

    with _search_backends({"searxng": searxng, "direct": direct}):
        result = await handlers.handle_web_search({"query": "q"}, ctx)

    assert result.is_error
    assert "SearXNG search failed: SearXNG returned HTTP 502" in result.output
    assert "Direct search failed: DDGS rate limited" in result.output
    assert "Browser search skipped: unavailable" in result.output
    assert result.metadata["backend"] is None
    assert result.metadata["fallback_reasons"] == {
        "browser": "unavailable",
        "searxng": "error",
        "direct": "error",
    }


@pytest.mark.asyncio
async def test_search_falls_back_when_a_backend_raises() -> None:
    class _Broken(_Search):
        async def search(self, query: str, **_kwargs: Any) -> ToolResult:
            raise ValueError("Expecting value: line 1 column 1 (char 0)")

    direct = _Search()
    ctx = _Context({"web_search_backends": ["brave", "direct"]})

    with _search_backends({"brave": _Broken(), "direct": direct}):
        result = await handlers.handle_web_search({"query": "q"}, ctx)

    assert not result.is_error
    assert result.metadata["backend"] == "direct"
    assert result.metadata["backends_attempted"] == ["brave", "direct"]
    assert result.metadata["fallback_reasons"] == {"brave": "error"}


@pytest.mark.asyncio
async def test_search_with_no_active_backend_uses_none() -> None:
    direct = _Search()
    ctx = _Context({"web_search_backends": [], "web_search_backend": "direct"})

    with _search_backends({"direct": direct}):
        result = await handlers.handle_web_search({"query": "q"}, ctx)

    assert result.is_error
    assert "No web search backend is active" in result.output
    assert direct.calls == []
    assert result.metadata["backends_attempted"] == []
    assert result.output.splitlines()[-1] == "Backends attempted: none"


@pytest.mark.asyncio
async def test_search_empty_everywhere_returns_no_results_without_error() -> None:
    ctx = _Context({"web_search_backends": ["searxng", "direct"]})

    with _search_backends({"searxng": _Search(_EMPTY), "direct": _Search(_EMPTY)}):
        result = await handlers.handle_web_search({"query": "q"}, ctx)

    assert not result.is_error
    assert result.output.startswith("No search results found.")
    assert result.metadata["fallback_reasons"] == {"searxng": "empty", "direct": "empty"}


@pytest.mark.asyncio
async def test_search_deadline_covers_all_attempts() -> None:
    slow = _Search(delay=5)
    direct = _Search()
    ctx = _Context({"web_search_backends": ["searxng", "direct"]})

    loop = asyncio.get_running_loop()
    started = loop.time()
    with _search_backends({"searxng": slow, "direct": direct}):
        result = await handlers.handle_web_search({"query": "q", "timeout": 1}, ctx)
    elapsed = loop.time() - started

    assert elapsed < 3
    assert result.is_error
    assert direct.calls == []
    assert result.metadata["fallback_reasons"] == {"searxng": "timeout", "direct": "timeout"}


@pytest.mark.asyncio
async def test_search_browser_slice_is_capped_so_the_next_backend_runs() -> None:
    browser = _Search(delay=5)
    direct = _Search()
    ctx = _Context(
        {"web_search_backends": ["browser", "direct"], "web_search_browser_budget_seconds": 1}
    )

    with _search_backends({"browser": browser, "direct": direct}):
        result = await handlers.handle_web_search({"query": "q", "timeout": 30}, ctx)

    assert browser.calls[0]["options"]["timeout"] == 1
    assert not result.is_error
    assert result.metadata["backend"] == "direct"
    assert result.metadata["fallback_reasons"] == {"browser": "timeout"}


@pytest.mark.asyncio
async def test_search_short_timeout_still_leaves_the_fallback_time() -> None:
    browser = _Search()
    direct = _Search()
    ctx = _Context({"web_search_backends": ["browser", "direct"]})

    with _search_backends({"browser": browser, "direct": direct}):
        await handlers.handle_web_search({"query": "q", "timeout": 30}, ctx)

    # The default 75 s budget exceeds the call's 30 s; half of it stays for direct.
    assert 14 <= browser.calls[0]["options"]["timeout"] <= 15


@pytest.mark.asyncio
async def test_search_browser_last_in_chain_keeps_the_whole_budget() -> None:
    searxng = _Search(_EMPTY)
    browser = _Search()
    ctx = _Context(
        {"web_search_backends": ["searxng", "browser"], "web_search_browser_budget_seconds": 10}
    )

    with _search_backends({"searxng": searxng, "browser": browser}):
        await handlers.handle_web_search({"query": "q", "timeout": 40}, ctx)

    assert browser.calls[0]["options"]["timeout"] > 30


@pytest.mark.asyncio
async def test_search_default_timeout_is_two_minutes() -> None:
    browser = _Search()
    ctx = _Context({"web_search_backends": ["browser"]})

    with _search_backends({"browser": browser}):
        await handlers.handle_web_search({"query": "q"}, ctx)
        await handlers.handle_web_search({"query": "q", "timeout": 999}, ctx)

    assert 119 <= browser.calls[0]["options"]["timeout"] <= 120
    assert 299 <= browser.calls[1]["options"]["timeout"] <= 300


class _Fetch:
    def __init__(self, result: ToolResult) -> None:
        self.result = result
        self.calls = 0
        self.timeouts: list[Any] = []

    async def fetch(self, url: str, **kwargs: Any) -> ToolResult:
        self.calls += 1
        self.timeouts.append(kwargs.get("timeout"))
        return self.result


def _fetch_backends(fakes: dict[str, _Fetch]):
    def resolve(metadata: dict[str, Any], name: str) -> Any:
        if name in fakes and fetch_backend_for(metadata, name) is not None:
            return fakes[name]
        return fetch_backend_for(metadata, name)

    return patch.object(handlers, "fetch_backend_for", side_effect=resolve)


@pytest.mark.asyncio
async def test_fetch_browser_backend_skips_direct() -> None:
    direct = _Fetch(ToolResult(output="direct must not run", is_error=True))
    browser = _Fetch(ToolResult(output="Rendered page. " * 40))
    ctx = _Context(
        {"web_fetch_backends": ["direct", "browser"]},
        shared_runtime_metadata={BROWSER_MANAGER_KEY: BrowserManager(enabled=True)},
    )

    with _fetch_backends({"direct": direct, "browser": browser}):
        result = await handlers.handle_web_fetch(
            {"url": "https://example.com/", "backend": "browser"}, ctx
        )

    assert not result.is_error
    assert direct.calls == 0
    assert browser.calls == 1
    assert result.metadata["backend"] == "browser"
    assert result.metadata["requested_backend"] == "browser"
    assert result.metadata["backends_attempted"] == ["browser"]


@pytest.mark.asyncio
async def test_fetch_unavailable_requested_backend_falls_back() -> None:
    direct = _Fetch(ToolResult(output="Direct page. " * 40))
    ctx = _Context({"web_fetch_backends": ["direct", "browser"]})

    with _fetch_backends({"direct": direct}):
        result = await handlers.handle_web_fetch(
            {"url": "https://example.com/", "backend": "browser"}, ctx
        )

    assert not result.is_error
    assert direct.calls == 1
    assert result.metadata["backend"] == "direct"
    assert result.metadata["fallback_reasons"] == {"browser": "unavailable"}
    assert result.metadata["primary_backend"] == "direct"


@pytest.mark.asyncio
async def test_fetch_without_browser_in_order_does_not_fall_back() -> None:
    direct = _Fetch(
        ToolResult(
            output="Direct HTTP fetch was blocked by Cloudflare",
            is_error=True,
            metadata={"cloudflare_blocked": True},
        )
    )
    ctx = _Context(
        {"web_fetch_backends": ["direct"]},
        shared_runtime_metadata={BROWSER_MANAGER_KEY: BrowserManager(enabled=True)},
    )

    with _fetch_backends({"direct": direct}):
        result = await handlers.handle_web_fetch({"url": "https://example.com/"}, ctx)

    assert result.is_error
    assert result.metadata["browser_fallback_skipped_reason"] == "browser_not_in_backend_order"
    assert result.metadata["backends_attempted"] == ["direct"]
    assert result.metadata["fallback_reasons"] == {"direct": "error"}


@pytest.mark.parametrize(
    ("metadata", "expected"),
    [({}, 48), ({"web_fetch_primary_budget_ratio": 0.25}, 30)],
)
@pytest.mark.asyncio
async def test_fetch_direct_attempt_leaves_the_rest_to_the_browser_fallback(
    metadata: dict[str, Any], expected: int
) -> None:
    direct = _Fetch(ToolResult(output="Direct page. " * 40))
    ctx = _Context(
        {"web_fetch_backends": ["direct", "browser"], **metadata},
        shared_runtime_metadata={BROWSER_MANAGER_KEY: BrowserManager(enabled=True)},
    )

    with _fetch_backends({"direct": direct}):
        result = await handlers.handle_web_fetch(
            {"url": "https://example.com/", "timeout": 120}, ctx
        )

    assert not result.is_error
    assert direct.timeouts == [expected]


@pytest.mark.asyncio
async def test_fetch_with_browser_fallback_disabled_keeps_the_whole_budget() -> None:
    direct = _Fetch(ToolResult(output="Direct page. " * 40))
    ctx = _Context(
        {"web_fetch_backends": ["direct", "browser"], "web_fetch_fallback_browser": False},
        shared_runtime_metadata={BROWSER_MANAGER_KEY: BrowserManager(enabled=True)},
    )

    with _fetch_backends({"direct": direct}):
        await handlers.handle_web_fetch({"url": "https://example.com/"}, ctx)

    assert direct.timeouts == [120]


@pytest.mark.asyncio
async def test_fetch_without_fallback_gives_the_direct_attempt_the_default_budget() -> None:
    direct = _Fetch(ToolResult(output="Direct page. " * 40))
    ctx = _Context({"web_fetch_backends": ["direct"]})

    with _fetch_backends({"direct": direct}):
        await handlers.handle_web_fetch({"url": "https://example.com/"}, ctx)
        await handlers.handle_web_fetch({"url": "https://example.com/", "timeout": 999}, ctx)

    assert direct.timeouts == [120, 300]


def _anchored_search(engines: list[str] | None = None) -> ToolResult:
    metadata: dict[str, Any] = {"search_engines_succeeded": engines} if engines else {}
    return build_search_tool_result(
        answer=None,
        results=[{"title": "First", "url": "https://example.com/a", "snippet": "alpha"}],
        metadata=metadata,
    )


def _assert_anchors_match_stored_output(result: ToolResult) -> None:
    stored = result.metadata["stored_output"].splitlines()
    for anchor in result.metadata["output_anchors"]:
        assert stored[anchor["start_line"] - 1] == f"[[{anchor['anchor']}]]"


@pytest.mark.asyncio
async def test_search_result_text_names_the_answering_backend() -> None:
    browser = _Search(_anchored_search(["google", "duckduckgo"]))
    ctx = _Context({"web_search_backends": ["browser", "direct"]})

    with _search_backends({"browser": browser, "direct": _Search()}):
        result = await handlers.handle_web_search({"query": "q"}, ctx)

    lines = result.output.splitlines()
    assert lines[:2] == ["[[backend]]", "Backend: browser (google, duckduckgo)"]
    assert "Fallback" not in result.output
    _assert_anchors_match_stored_output(result)


@pytest.mark.asyncio
async def test_search_result_text_reports_the_fallback_and_its_reason() -> None:
    ctx = _Context({"web_search_backends": ["searxng", "direct"]})

    with _search_backends({"searxng": _Search(_EMPTY), "direct": _Search(_anchored_search())}):
        result = await handlers.handle_web_search({"query": "q"}, ctx)

    lines = result.output.splitlines()
    assert lines[1:3] == ["Backend: direct", "Fallback: searxng → direct (searxng: empty)"]
    _assert_anchors_match_stored_output(result)


@pytest.mark.asyncio
async def test_search_failure_text_lists_the_attempted_backends() -> None:
    searxng = _Search(ToolResult(output="SearXNG returned HTTP 502", is_error=True))
    direct = _Search(ToolResult(output="DDGS rate limited", is_error=True))
    ctx = _Context({"web_search_backends": ["searxng", "direct"]})

    with _search_backends({"searxng": searxng, "direct": direct}):
        result = await handlers.handle_web_search({"query": "q"}, ctx)

    assert result.is_error
    assert result.output.splitlines()[-1] == (
        "Backends attempted: searxng → direct (searxng: error, direct: error)"
    )


@pytest.mark.asyncio
async def test_search_without_results_still_names_what_was_tried() -> None:
    ctx = _Context({"web_search_backends": ["searxng", "direct"]})

    with _search_backends({"searxng": _Search(_EMPTY), "direct": _Search(_EMPTY)}):
        result = await handlers.handle_web_search({"query": "q"}, ctx)

    assert result.output.splitlines() == [
        "No search results found.",
        "Backend: direct",
        "Fallback: searxng → direct (searxng: empty, direct: empty)",
    ]


@pytest.mark.asyncio
async def test_fetch_browser_fallback_reports_the_challenge_in_the_metadata_section(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    url = "https://example.com/"
    direct = _Fetch(
        ToolResult(
            output="Direct HTTP fetch was blocked by Cloudflare",
            is_error=True,
            metadata={"cloudflare_blocked": True},
        )
    )
    browser = _Fetch(
        ToolResult(
            output="Rendered page. " * 40,
            metadata={
                "browser_fetch_mode": "headed",
                "browser_challenge_attempted": True,
                "browser_challenge_resolved": True,
                "browser_captcha": {"provider": "recaptcha", "state": "solved"},
                "extracted_document": {"title": "Example page", "url": url},
            },
        )
    )
    monkeypatch.setattr(handlers, "_browser_fallback_attempts", lambda _m: [("headed", browser)])
    ctx = _Context(
        {"web_fetch_backends": ["direct", "browser"]},
        shared_runtime_metadata={BROWSER_MANAGER_KEY: BrowserManager(enabled=True)},
    )

    with _fetch_backends({"direct": direct}):
        result = await handlers.handle_web_fetch({"url": url}, ctx)

    assert not result.is_error
    lines = result.output.splitlines()
    assert lines[0] == "[[metadata]]"
    assert lines[1:5] == [
        "Backend: browser (headed)",
        "Fallback: direct → browser (direct: error)",
        "Challenge: cloudflare resolved",
        "Captcha: recaptcha solved",
    ]
    assert "Title: Example page" in lines[5:8]
    _assert_anchors_match_stored_output(result)


@pytest.mark.asyncio
async def test_fetch_browser_failure_reports_the_captcha_before_the_attempted_backends(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    direct = _Fetch(
        ToolResult(
            output="Direct HTTP fetch was blocked by Cloudflare",
            is_error=True,
            metadata={"cloudflare_blocked": True},
        )
    )
    browser = _Fetch(
        ToolResult(
            output="The site requires a captcha.",
            is_error=True,
            metadata={
                "browser_failure_category": "captcha_required",
                "browser_block_signal": "captcha:recaptcha",
                "browser_challenge_attempted": True,
                "browser_challenge_resolved": False,
                "browser_captcha": {"provider": "recaptcha", "state": "unsolved"},
            },
        )
    )
    monkeypatch.setattr(handlers, "_browser_fallback_attempts", lambda _m: [("headed", browser)])
    ctx = _Context(
        {"web_fetch_backends": ["direct", "browser"]},
        shared_runtime_metadata={BROWSER_MANAGER_KEY: BrowserManager(enabled=True)},
    )

    with _fetch_backends({"direct": direct}):
        result = await handlers.handle_web_fetch({"url": "https://example.com/"}, ctx)

    assert result.is_error
    assert result.output.splitlines()[-3:] == [
        "Challenge: cloudflare unresolved",
        "Captcha: recaptcha unsolved",
        "Backends attempted: direct → browser (direct: error, browser: error)",
    ]


@pytest.mark.asyncio
async def test_fetch_failure_of_the_only_browser_attempt_lists_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    failed = ToolResult(
        output="Browser fetch timed out after 5s.",
        is_error=True,
        metadata={
            "backend": None,
            "backends_attempted": ["browser"],
            "fallback_reasons": {"browser": "timeout"},
        },
    )

    async def own_session(*_args: Any, **_kwargs: Any) -> tuple[ToolResult, bool]:
        return failed, False

    monkeypatch.setattr(handlers, "_fetch_in_own_session", own_session)
    ctx = _Context({"web_fetch_backends": ["browser"]})

    result = await handlers.handle_web_fetch({"url": "https://example.com/"}, ctx)

    assert result.is_error
    assert result.output.splitlines()[-1] == "Backends attempted: browser (browser: timeout)"


@pytest.mark.asyncio
async def test_fetch_failure_text_lists_the_attempted_backends() -> None:
    direct = _Fetch(
        ToolResult(
            output="Direct HTTP fetch was blocked by Cloudflare",
            is_error=True,
            metadata={"cloudflare_blocked": True},
        )
    )
    ctx = _Context({"web_fetch_backends": ["direct"]})

    with _fetch_backends({"direct": direct}):
        result = await handlers.handle_web_fetch({"url": "https://example.com/"}, ctx)

    assert result.is_error
    assert result.output.splitlines()[-1] == "Backends attempted: direct (direct: error)"
