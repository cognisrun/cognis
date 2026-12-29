"""Pure parsers for search engine result pages rendered in the executor browser.

Each ``parse_<engine>`` takes the page HTML (``page.content()``) and the page
URL and returns organic results in page order. ``detect_block`` classifies
captcha, rate-limit, and consent interstitials so the backend can fall back to
another engine.

Engine notes (verified against live pages, December 2026):

* Google links point at ``/goto?url=<opaque token>``; the destination is only
  known after following that redirect, so the parser returns the absolute
  ``/goto`` URL and the backend resolves it (see :func:`is_google_redirect`).
  Legacy ``/url?q=`` links are decoded here.
* DuckDuckGo's HTML endpoint wraps links in ``/l/?uddg=<url>``.
* Brave cloaks web result links (``/go/v1/<token>``, resolved by page script on
  click); only direct links are returned, which in practice limits Brave to its
  news vertical.
* Startpage links point directly at the destination.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from urllib.parse import parse_qs, parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup, Tag


@dataclass(frozen=True)
class SerpResult:
    """One organic result from a search engine result page."""

    title: str
    url: str
    snippet: str
    published: str | None
    engine: str
    rank: int


_TRACKING_PARAMS = frozenset(
    {"srsltid", "gclid", "fbclid", "msclkid", "yclid", "mc_cid", "mc_eid", "_hsenc", "_hsmi"}
)
_MONTHS = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "sept": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}
_RELATIVE_DATE = re.compile(
    r"^(?:(\d+)|an?)\s+(minute|min|hour|day|week|month|year)s?\s+ago$", re.IGNORECASE
)
_DAY_MONTH_YEAR = re.compile(r"^(\d{1,2})\s+([A-Za-z]{3,9})\.?\s+(\d{4})$")
_MONTH_DAY_YEAR = re.compile(r"^([A-Za-z]{3,9})\.?\s+(\d{1,2}),?\s+(\d{4})$")
_ISO_DATE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})")
# Snippets often start with the publication date: "14 Dec 2026 — text" or
# "3 days ago ... text".
_LEADING_DATE = re.compile(r"^\s*(?P<date>[^—–]{3,30}?)\s*(?:—|–|\.\.\.|·|-)\s+")


def normalize_published(text: str | None) -> str | None:
    """Return an ISO date or an ``N units ago`` phrase for a SERP date label."""
    value = " ".join((text or "").split()).strip(" —–-·.")
    if not value:
        return None
    lowered = value.lower()
    if lowered in {"yesterday", "today"}:
        return lowered if lowered == "yesterday" else "0 days ago"
    relative = _RELATIVE_DATE.match(value)
    if relative:
        amount = relative.group(1) or "1"
        unit = {"min": "minute"}.get(relative.group(2).lower(), relative.group(2).lower())
        return f"{amount} {unit}{'' if amount == '1' else 's'} ago"
    iso = _ISO_DATE.match(value)
    if iso:
        return _iso(int(iso.group(1)), int(iso.group(2)), int(iso.group(3)))
    day_first = _DAY_MONTH_YEAR.match(value)
    if day_first:
        month = _MONTHS.get(day_first.group(2).lower()[:4]) or _MONTHS.get(
            day_first.group(2).lower()[:3]
        )
        if month:
            return _iso(int(day_first.group(3)), month, int(day_first.group(1)))
    month_first = _MONTH_DAY_YEAR.match(value)
    if month_first:
        month = _MONTHS.get(month_first.group(1).lower()[:4]) or _MONTHS.get(
            month_first.group(1).lower()[:3]
        )
        if month:
            return _iso(int(month_first.group(3)), month, int(month_first.group(2)))
    return None


def _iso(year: int, month: int, day: int) -> str | None:
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return None


def split_leading_date(snippet: str) -> tuple[str | None, str]:
    """Split a recognised leading date label from a snippet."""
    match = _LEADING_DATE.match(snippet)
    if match:
        published = normalize_published(match.group("date"))
        if published:
            return published, snippet[match.end() :].strip()
    return None, snippet


def clean_result_url(url: str) -> str:
    """Drop tracking parameters and text-fragment anchors from a result URL."""
    parts = urlsplit(url)
    query = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key.lower() not in _TRACKING_PARAMS and not key.lower().startswith("utm_")
    ]
    fragment = "" if parts.fragment.startswith(":~:") else parts.fragment
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), fragment))


def normalized_url_key(url: str) -> str:
    """Return a dedupe key: scheme- and www-insensitive, tracking-free, no fragment."""
    parts = urlsplit(clean_result_url(url))
    host = (parts.hostname or "").lower().removeprefix("www.")
    path = parts.path.rstrip("/") or "/"
    query = urlencode(sorted(parse_qsl(parts.query, keep_blank_values=True)))
    return f"{host}{path}?{query}" if query else f"{host}{path}"


def is_google_redirect(url: str) -> bool:
    """Return whether ``url`` is an opaque Google ``/goto`` link that needs resolving."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    return parts.path == "/goto" and (host == "google.com" or host.endswith(".google.com"))


def google_redirect_target(location: str | None, body: str | None = None) -> str | None:
    """Return the destination of a resolved Google ``/goto`` response."""
    candidate = location
    if not candidate and body:
        match = re.search(r'<a\s+href="(https?://[^"]+)"', body, re.IGNORECASE)
        candidate = match.group(1) if match else None
    if not candidate or not _is_http(candidate) or _is_engine_host(candidate, "google"):
        return None
    return clean_result_url(candidate.replace("&amp;", "&"))


def detect_block(engine: str, url: str, html: str, status: int | None = None) -> str | None:
    """Classify a result page as ``captcha``, ``rate_limited`` or ``consent``."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    lowered = html.lower()
    if host.startswith("consent.") or (
        engine == "google"
        and "before you continue to google" in lowered
        and 'id="rso"' not in lowered
    ):
        return "consent"
    if "challenges.cloudflare.com" in lowered and status in {403, 429, 503}:
        return "captcha"
    if "<title>just a moment" in lowered:
        return "captcha"
    if engine == "google":
        if parts.path.startswith("/sorry") or 'id="captcha-form"' in lowered:
            return "captcha"
        if "google.com/recaptcha" in lowered and 'id="rso"' not in lowered:
            return "captcha"
        if "our systems have detected unusual traffic" in lowered:
            return "captcha"
    elif engine == "duckduckgo":
        if "anomaly-modal" in lowered or "bots use duckduckgo too" in lowered:
            return "captcha"
    elif engine == "brave":
        if "captcha" in parts.path.lower() or "pow-captcha" in lowered:
            return "captcha"
    elif engine == "startpage" and (
        "captcha" in parts.path.lower() or "g-recaptcha" in lowered or "h-captcha" in lowered
    ):
        return "captcha"
    if status == 429:
        return "rate_limited"
    return None


def parse_google(html: str, base_url: str) -> list[SerpResult]:
    """Parse Google web and news (``tbm=nws``) result pages."""
    soup = BeautifulSoup(html, "lxml")
    root = soup.select_one("#rso") or soup.select_one("#search")
    if root is None:
        return []
    results: list[SerpResult] = []
    seen: set[str] = set()
    for anchor in root.select("a[href]"):
        heading = anchor.select_one("h3, [role=heading]")
        if heading is None:
            continue
        url = _google_href(str(anchor.get("href") or ""), base_url)
        title = _text(heading)
        if not url or not title or url in seen:
            continue
        container = _google_container(anchor, root)
        snippet_node = container.select_one("[data-sncf], .VwiC3b, .UqSP2b")
        snippet = _text(snippet_node) if snippet_node is not None else ""
        if snippet == title:
            snippet = ""
        published = None
        date_node = container.select_one("span.YrbPuc, .LfVVr")
        if date_node is not None:
            published = normalize_published(_text(date_node))
        leading, stripped = split_leading_date(snippet)
        if leading:
            published = published or leading
            snippet = stripped
        seen.add(url)
        results.append(
            SerpResult(
                title=title,
                url=url,
                snippet=snippet,
                published=published,
                engine="google",
                rank=len(results) + 1,
            )
        )
    return results


def _google_href(href: str, base_url: str) -> str | None:
    absolute = urljoin(base_url, href)
    parts = urlsplit(absolute)
    host = (parts.hostname or "").lower()
    if host == "google.com" or host.endswith(".google.com"):
        if parts.path == "/url":
            params = parse_qs(parts.query)
            target = (params.get("q") or params.get("url") or [""])[0]
            return clean_result_url(target) if _is_http(target) else None
        if parts.path == "/goto" and parse_qs(parts.query).get("url"):
            return absolute
        return None
    return clean_result_url(absolute) if _is_http(absolute) else None


def _google_container(anchor: Tag, root: Tag) -> Tag:
    node: Tag = anchor
    while isinstance(node.parent, Tag) and node.parent is not root:
        node = node.parent
        if node.has_attr("data-hveid") or node.has_attr("data-news-doc-id"):
            return node
    return node


def parse_duckduckgo(html: str, base_url: str) -> list[SerpResult]:
    """Parse the JavaScript-free ``html.duckduckgo.com/html/`` result page."""
    soup = BeautifulSoup(html, "lxml")
    results: list[SerpResult] = []
    seen: set[str] = set()
    for node in soup.select(".result"):
        if "result--ad" in (node.get("class") or ()):
            continue
        anchor = node.select_one("a.result__a[href]")
        if anchor is None:
            continue
        url = _duckduckgo_href(str(anchor.get("href") or ""), base_url)
        title = _text(anchor)
        if not url or not title or url in seen:
            continue
        snippet_node = node.select_one(".result__snippet")
        snippet = _text(snippet_node) if snippet_node is not None else ""
        published, snippet = split_leading_date(snippet)
        timestamp = node.select_one(".result__timestamp")
        if timestamp is not None:
            published = normalize_published(_text(timestamp)) or published
        seen.add(url)
        results.append(
            SerpResult(
                title=title,
                url=url,
                snippet=snippet,
                published=published,
                engine="duckduckgo",
                rank=len(results) + 1,
            )
        )
    return results


def _duckduckgo_href(href: str, base_url: str) -> str | None:
    absolute = urljoin(base_url, href)
    parts = urlsplit(absolute)
    host = (parts.hostname or "").lower()
    if host == "duckduckgo.com" or host.endswith(".duckduckgo.com"):
        if parts.path.startswith("/l/"):
            target = (parse_qs(parts.query).get("uddg") or [""])[0]
            return clean_result_url(target) if _is_http(target) else None
        # Ads go through /y.js; any other own link is navigation.
        return None
    return clean_result_url(absolute) if _is_http(absolute) else None


def parse_brave(html: str, base_url: str) -> list[SerpResult]:
    """Parse Brave web and news result pages; cloaked ``/go/`` links are skipped."""
    soup = BeautifulSoup(html, "lxml")
    results: list[SerpResult] = []
    seen: set[str] = set()
    for node in soup.select('[data-type="web"], [data-type="news"]'):
        anchor = node.select_one("a.l1[href]") or node.select_one("a[href]")
        if anchor is None:
            continue
        url = urljoin(base_url, str(anchor.get("href") or ""))
        if not _is_http(url) or _is_engine_host(url, "brave"):
            continue
        url = clean_result_url(url)
        title_node = node.select_one(".title")
        title = _text(title_node) if title_node is not None else _text(anchor)
        if not title or url in seen:
            continue
        snippet_node = node.select_one(
            ".generic-snippet .content, .description, .snippet-description"
        )
        snippet = _text(snippet_node) if snippet_node is not None else ""
        published, snippet = split_leading_date(snippet)
        age = node.select_one(".age-snippet, .age")
        if age is not None:
            published = normalize_published(_text(age)) or published
        seen.add(url)
        results.append(
            SerpResult(
                title=title,
                url=url,
                snippet=snippet,
                published=published,
                engine="brave",
                rank=len(results) + 1,
            )
        )
    return results


def parse_startpage(html: str, base_url: str) -> list[SerpResult]:
    """Parse Startpage web result pages."""
    soup = BeautifulSoup(html, "lxml")
    results: list[SerpResult] = []
    seen: set[str] = set()
    for node in soup.select(".w-gl .result, div.result"):
        anchor = node.select_one("a.result-title[href], a.result-link[href]")
        if anchor is None:
            continue
        url = urljoin(base_url, str(anchor.get("href") or ""))
        if not _is_http(url) or _is_engine_host(url, "startpage"):
            continue
        url = clean_result_url(url)
        heading = node.select_one("h2, h3")
        title = _text(heading) if heading is not None else _text(anchor)
        if not title or url in seen:
            continue
        snippet_node = node.select_one("p.description, .description")
        snippet = _text(snippet_node) if snippet_node is not None else ""
        published, snippet = split_leading_date(snippet)
        seen.add(url)
        results.append(
            SerpResult(
                title=title,
                url=url,
                snippet=snippet,
                published=published,
                engine="startpage",
                rank=len(results) + 1,
            )
        )
    return results


def _text(node: Tag | None) -> str:
    if node is None:
        return ""
    return " ".join(node.get_text(" ", strip=True).split())


def _is_http(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme in {"http", "https"} and bool(parts.hostname)


def _is_engine_host(url: str, engine: str) -> bool:
    host = (urlsplit(url).hostname or "").lower()
    domains = {
        "google": ("google.com",),
        "brave": ("brave.com",),
        "startpage": ("startpage.com",),
        "duckduckgo": ("duckduckgo.com",),
    }[engine]
    return any(host == domain or host.endswith(f".{domain}") for domain in domains)
