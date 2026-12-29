"""Search result page parsers on synthetic, minimal engine-shaped HTML."""

from __future__ import annotations

from urllib.parse import quote

from cognis.tools.executor.web.backends import serp

GOOGLE_BASE = "https://www.google.com/search?q=widgets&hl=en"
DDG_BASE = "https://html.duckduckgo.com/html/?q=widgets"
BRAVE_BASE = "https://search.brave.com/news?q=widgets"
STARTPAGE_BASE = "https://www.startpage.com/do/search?q=widgets"


def _google_page(items: str) -> str:
    return f"<html><body><div id='search'><div id='rso'>{items}</div></div></body></html>"


def test_google_parses_direct_goto_and_legacy_redirect_links() -> None:
    html = _google_page(
        """
        <div data-hveid="a1">
          <a href="https://docs.example.org/widgets?srsltid=abc&amp;page=2"><h3>Widget docs</h3></a>
          <div class="VwiC3b"><span>14 Dec 2026 — </span>How widgets work.</div>
        </div>
        <div data-hveid="a2">
          <a href="/goto?url=CAESopaquetoken"><h3>Opaque result</h3></a>
          <div data-sncf="1">Second snippet</div>
        </div>
        <div data-hveid="a3">
          <a href="/url?q=https://blog.example.org/post%3Futm_source%3Dx&amp;sa=U"><h3>Blog</h3></a>
        </div>
        <div data-hveid="a4"><a href="/search?q=related"><h3>Related searches</h3></a></div>
        <div data-hveid="a5"><a href="https://maps.google.com/x"><h3>Map</h3></a></div>
        """
    )

    results = serp.parse_google(html, GOOGLE_BASE)

    assert [(r.rank, r.title, r.url) for r in results] == [
        (1, "Widget docs", "https://docs.example.org/widgets?page=2"),
        (2, "Opaque result", "https://www.google.com/goto?url=CAESopaquetoken"),
        (3, "Blog", "https://blog.example.org/post"),
    ]
    assert results[0].snippet == "How widgets work."
    assert results[0].published == "2026-12-14"
    assert results[1].snippet == "Second snippet"
    assert serp.is_google_redirect(results[1].url)
    assert not serp.is_google_redirect(results[0].url)
    assert {r.engine for r in results} == {"google"}


def test_google_news_card_uses_role_heading_and_relative_date() -> None:
    html = _google_page(
        """
        <div data-news-doc-id="n1">
          <a href="https://news.example.org/story">
            <div role="heading">Widget prices fall</div>
            <div class="UqSP2b">Prices dropped this week.</div>
            <span class="YrbPuc">3 days ago</span>
          </a>
        </div>
        """
    )

    [result] = serp.parse_google(html, GOOGLE_BASE)

    assert result.title == "Widget prices fall"
    assert result.snippet == "Prices dropped this week."
    assert result.published == "3 days ago"


def test_google_redirect_target_reads_location_or_body() -> None:
    assert (
        serp.google_redirect_target("https://example.org/a?utm_medium=x&id=1")
        == "https://example.org/a?id=1"
    )
    assert (
        serp.google_redirect_target(None, '<A HREF="https://example.org/b">here</A>')
        == "https://example.org/b"
    )
    assert serp.google_redirect_target("https://www.google.com/sorry/index") is None
    assert serp.google_redirect_target(None, "<html>no link</html>") is None


def test_duckduckgo_decodes_uddg_and_skips_ads() -> None:
    target = quote("https://example.org/guide?utm_campaign=x&lang=en", safe="")
    html = f"""
    <div class="results">
      <div class="result results_links result--ad">
        <a class="result__a" href="https://duckduckgo.com/y.js?ad=1">Sponsored</a>
      </div>
      <div class="result results_links web-result">
        <a class="result__a" href="//duckduckgo.com/l/?uddg={target}&amp;rut=abc">Guide</a>
        <a class="result__snippet" href="#">2026-12-01T00:00:00 Guide snippet text</a>
      </div>
      <div class="result results_links web-result">
        <a class="result__a" href="https://second.example.org/">Second</a>
        <a class="result__snippet">Plain snippet</a>
        <span class="result__timestamp">2 weeks ago</span>
      </div>
    </div>
    """

    results = serp.parse_duckduckgo(html, DDG_BASE)

    assert [(r.rank, r.title, r.url) for r in results] == [
        (1, "Guide", "https://example.org/guide?lang=en"),
        (2, "Second", "https://second.example.org/"),
    ]
    assert results[1].published == "2 weeks ago"


def test_brave_keeps_direct_links_and_skips_cloaked_ones() -> None:
    html = """
    <div id="results">
      <div class="snippet" data-type="web">
        <a class="l1" href="/go/v1/opaque"><div class="title">Cloaked</div></a>
      </div>
      <div class="snippet" data-type="news">
        <a href="https://news.example.org/widgets?utm_source=brave">
          <div class="title">Widget news</div></a>
        <div class="description">Fresh widget news.</div>
        <span class="age">Nov 20, 2026</span>
      </div>
    </div>
    """

    [result] = serp.parse_brave(html, BRAVE_BASE)

    assert (result.title, result.url) == ("Widget news", "https://news.example.org/widgets")
    assert result.snippet == "Fresh widget news."
    assert result.published == "2026-11-20"


def test_startpage_parses_result_containers() -> None:
    html = """
    <div class="w-gl">
      <div class="result">
        <a class="result-title result-link" href="https://example.org/one#:~:text=widget">
          <h2>One</h2></a>
        <p class="description">5 Jan 2026 ... First description.</p>
      </div>
      <div class="result">
        <a class="result-title result-link" href="https://www.startpage.com/sp/ad">
          <h2>Startpage own</h2></a>
      </div>
      <div class="result">
        <a class="result-title result-link" href="https://example.org/two"><h2>Two</h2></a>
      </div>
    </div>
    """

    results = serp.parse_startpage(html, STARTPAGE_BASE)

    assert [(r.rank, r.title, r.url) for r in results] == [
        (1, "One", "https://example.org/one"),
        (2, "Two", "https://example.org/two"),
    ]
    assert results[0].published == "2026-01-05"
    assert results[0].snippet == "First description."


def test_empty_and_unrelated_pages_yield_no_results() -> None:
    empty = "<html><body><p>No results.</p></body></html>"
    assert serp.parse_google(empty, GOOGLE_BASE) == []
    assert serp.parse_duckduckgo(empty, DDG_BASE) == []
    assert serp.parse_brave(empty, BRAVE_BASE) == []
    assert serp.parse_startpage(empty, STARTPAGE_BASE) == []


def test_detect_block_classifies_captcha_rate_limit_and_consent() -> None:
    assert (
        serp.detect_block("google", "https://www.google.com/sorry/index?continue=x", "<html/>")
        == "captcha"
    )
    assert (
        serp.detect_block("google", "https://consent.google.com/ml?continue=x", "<html/>")
        == "consent"
    )
    assert (
        serp.detect_block(
            "duckduckgo", DDG_BASE, "<div class='anomaly-modal__title'>Unfortunately</div>"
        )
        == "captcha"
    )
    assert (
        serp.detect_block(
            "startpage",
            STARTPAGE_BASE,
            "<script src='https://challenges.cloudflare.com/x.js'></script>",
            403,
        )
        == "captcha"
    )
    assert serp.detect_block("brave", "https://search.brave.com/search", "<html/>", 429) == (
        "rate_limited"
    )
    assert serp.detect_block("google", GOOGLE_BASE, _google_page(""), 200) is None


def test_normalized_url_key_dedupes_scheme_www_and_tracking() -> None:
    assert serp.normalized_url_key(
        "http://www.example.org/a/?utm_source=x&b=2&a=1"
    ) == serp.normalized_url_key("https://example.org/a?a=1&b=2&srsltid=zzz")
