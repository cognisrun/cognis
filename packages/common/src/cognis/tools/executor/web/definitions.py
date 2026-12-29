"""Dynamic web tool definitions based on available backends.

Web tool schemas are generated at runtime so the LLM only sees
backends and parameters that are actually configured. This prevents
the LLM from attempting to use unavailable backends or backend-specific
parameters.
"""

from __future__ import annotations

from cognis.models.tool import NativeToolDefinition as ToolDefinition
from cognis.models.tool import ToolSource

_EXECUTOR_SOURCE = ToolSource(type="executor")

# Runtime metadata keys the controller sends from validated web settings and
# the executor reads with its own defaults; a missing key means the default.
WEB_KNOB_METADATA_KEYS: tuple[str, ...] = (
    "web_browser_search_engines",
    "web_browser_search_parallel",
    "web_browser_search_max_sessions_per_user",
    "web_browser_search_session_idle_seconds",
    "web_browser_search_min_interval_seconds",
    "web_browser_search_captcha_cooldown_seconds",
    "web_browser_human_timing",
    "web_search_browser_budget_seconds",
    "web_fetch_primary_budget_ratio",
)

DEFAULT_WEB_TIMEOUT_SECONDS = 120
MAX_WEB_TIMEOUT_SECONDS = 300
# The router's hard limit sits above the longest budget a call may ask for,
# with room for a browser open cancelled at that budget to tear down (the
# browser manager allows it 15 seconds) and still return a structured result.
_TOOL_TIMEOUT_SECONDS = MAX_WEB_TIMEOUT_SECONDS + 30


_SEARCH_BACKEND_DESCRIPTIONS: dict[str, str] = {
    "browser": (
        "real Chrome on the executor querying Google/DuckDuckGo/Brave/Startpage; "
        "best relevance and site: support, a few seconds slower"
    ),
    "searxng": "fast self-hosted metasearch, strong for Czech",
    "brave": "Brave Search API",
    "tavily": "Tavily search API",
    "direct": "DDGS scraping, last resort",
}

_FETCH_BACKEND_DESCRIPTIONS: dict[str, str] = {
    "direct": "plain HTTP fetch; retries through a browser when the page is blocked or empty",
    "browser": "real browser on the executor; renders JavaScript and passes bot checks, slower",
    "tavily": "Tavily extract API",
}


def web_tool_definitions(
    search_backends: list[str],
    fetch_backends: list[str],
) -> list[ToolDefinition]:
    """Generate web tool definitions for the active backends.

    Args:
        search_backends: Active ``web_search`` backends in priority order.
        fetch_backends: Active ``web_fetch`` backends in priority order.
    """
    search_backends = list(search_backends)
    fetch_backends = list(fetch_backends)

    has_tavily_search = "tavily" in search_backends
    has_tavily_fetch = "tavily" in fetch_backends

    tools: list[ToolDefinition] = [
        _build_web_fetch(fetch_backends),
        _build_web_search(search_backends),
        # Crawl + map are always available — implementation auto-selects
        # the Tavily-native engine when fetch_backend=tavily, otherwise the
        # in-tree DIY orchestrator is used.
        _build_web_crawl(has_tavily_fetch),
        _build_web_map(has_tavily_fetch),
    ]

    # web_research stays Tavily-only by design: the agent loop is the
    # default research path on top of web_search + web_fetch.
    if has_tavily_search or has_tavily_fetch:
        tools.append(_build_web_research())

    return tools


def _backend_property(backends: list[str], descriptions: dict[str, str]) -> dict[str, object]:
    lines = [f"{name}: {descriptions.get(name, name)}" for name in backends]
    return {
        "type": "string",
        "enum": list(backends),
        "description": (
            "Backend to use first. Omit to use the configured priority order; "
            "results report which backend answered.\n" + "\n".join(lines)
        ),
    }


# ---------------------------------------------------------------------------
# web_fetch
# ---------------------------------------------------------------------------


def _build_web_fetch(backends: list[str]) -> ToolDefinition:
    properties: dict[str, object] = {
        "url": {"type": "string", "description": "URL to fetch"},
        "format": {
            "type": "string",
            "enum": ["text", "markdown", "html"],
            "description": "Output format (default: markdown)",
        },
        "timeout": {
            "type": "integer",
            "description": (
                f"Timeout in seconds for the whole fetch including the browser fallback "
                f"(default: {DEFAULT_WEB_TIMEOUT_SECONDS}, max {MAX_WEB_TIMEOUT_SECONDS})."
            ),
        },
        "include_media": {
            "type": "string",
            "enum": ["none", "metadata"],
            "description": "Direct/browser: return extracted media references such as hero and inline images (default: metadata)",
        },
        "media_limit": {
            "type": "integer",
            "minimum": 0,
            "maximum": 50,
            "description": "Maximum media references to include (default: 10, max 50)",
        },
        "credential_ref": {
            "type": "string",
            "description": (
                "Only for pages that need a login: $credential:<id> of a username_password "
                "or browser_storage_state credential bound to the site. Find one with "
                "list_credentials(domain=...). The fetch then runs in the executor browser "
                "with a profile kept for that credential."
            ),
        },
        "totp_ref": {
            "type": "string",
            "description": (
                "$credential:<id>.otp for a login that asks for a one-time code; "
                "needs a username_password credential_ref."
            ),
        },
    }

    if len(backends) >= 2:
        properties["backend"] = _backend_property(backends, _FETCH_BACKEND_DESCRIPTIONS)

    desc = (
        "Fetch content from a URL and return it as text or markdown. "
        + (
            f"Backends in priority order: {', '.join(backends)}. "
            if backends
            else "No fetch backend is active; calls report an error. "
        )
        + "Direct fetches automatically retry through a headed browser when "
        "available, otherwise through a headless browser, when the controller "
        "is configured to do so; a backend the executor cannot run is skipped."
    )

    return ToolDefinition(
        name="web_fetch",
        description=desc,
        parameters={"type": "object", "properties": properties, "required": ["url"]},
        source=_EXECUTOR_SOURCE,
        category="web",
        read_only=True,
        content_trust="untrusted",
        timeout_seconds=_TOOL_TIMEOUT_SECONDS,
    )


# ---------------------------------------------------------------------------
# web_search
# ---------------------------------------------------------------------------


def _build_web_search(backends: list[str]) -> ToolDefinition:
    has_tavily = "tavily" in backends
    has_brave = "brave" in backends
    properties: dict[str, object] = {
        "query": {"type": "string", "description": "Search query"},
        "num_results": {
            "type": "integer",
            "description": "Number of results (default: 8, max varies by backend)",
        },
        "timeout": {
            "type": "integer",
            "description": (
                "Timeout in seconds for the whole search including fallbacks "
                f"(default: {DEFAULT_WEB_TIMEOUT_SECONDS}, max {MAX_WEB_TIMEOUT_SECONDS})."
            ),
        },
        "include_images": {
            "type": "boolean",
            "description": (
                "Include image references usable as lazy artifacts in rich deliverables. "
                "Direct uses DDGS image metasearch; Tavily returns query-related images."
            ),
        },
        "image_limit": {
            "type": "integer",
            "minimum": 0,
            "maximum": 50,
            "description": "Maximum image references to return when include_images is enabled (default: 10, max 50)",
        },
        "include_domains": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Prefer results from these domains",
        },
        "exclude_domains": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Exclude results from these domains",
        },
        "time_range": {
            "type": "string",
            "enum": ["any", "day", "week", "month", "year"],
            "description": (
                "Provider-neutral freshness window. Use 'any' for stable resources, "
                "exact identifiers, repositories, papers, videos, and documents "
                "(default: any)."
            ),
        },
        "search_mode": {
            "type": "string",
            "enum": ["web", "news", "images", "videos"],
            "description": (
                "Search vertical. Images and videos request focused media results; "
                "include_images instead adds auxiliary images to another mode."
            ),
        },
        "result_type": {
            "type": "string",
            "enum": ["paper", "repository", "discussion", "document"],
            "description": "Optional preferred content shape within the selected search mode.",
        },
    }

    # Tavily-specific params
    if has_tavily:
        properties["search_depth"] = {
            "type": "string",
            "enum": ["basic", "advanced", "fast", "ultra-fast"],
            "description": "Tavily: search depth (default: basic)",
        }
        properties["topic"] = {
            "type": "string",
            "enum": ["general", "news", "finance"],
            "description": "Tavily: topic category (default: general)",
        }
        properties["include_answer"] = {
            "oneOf": [
                {"type": "boolean"},
                {"type": "string", "enum": ["basic", "advanced"]},
            ],
            "description": "Tavily: generate LLM answer from results",
        }
        properties["include_raw_content"] = {
            "oneOf": [
                {"type": "boolean"},
                {"type": "string", "enum": ["markdown", "text"]},
            ],
            "description": "Tavily: include cleaned raw page content",
        }
        properties["include_image_descriptions"] = {
            "type": "boolean",
            "description": "Tavily: include image descriptions when images are returned",
        }
        properties["chunks_per_source"] = {
            "type": "integer",
            "minimum": 1,
            "maximum": 3,
            "description": "Tavily: max relevant snippets per source (advanced depth only)",
        }
        properties["auto_parameters"] = {
            "type": "boolean",
            "description": "Tavily: automatically tune search parameters from the query",
        }
        properties["start_date"] = {
            "type": "string",
            "description": "Tavily: include results after this date (YYYY-MM-DD)",
        }
        properties["end_date"] = {
            "type": "string",
            "description": "Tavily: include results before this date (YYYY-MM-DD)",
        }
        properties["exact_match"] = {
            "type": "boolean",
            "description": "Tavily: enforce exact quoted phrase matches in the query",
        }
        properties["include_usage"] = {
            "type": "boolean",
            "description": "Tavily: include search credit usage in the response",
        }
        properties["include_favicon"] = {
            "type": "boolean",
            "description": "Tavily: include favicon URLs for results",
        }

    # Brave-specific params
    if has_brave:
        properties["freshness"] = {
            "type": "string",
            "description": "Brave: freshness filter — 'pd','pw','pm','py' or date range",
        }
        properties["extra_snippets"] = {
            "type": "boolean",
            "description": "Brave: include up to 5 extra text excerpts per result",
        }
        properties["safesearch"] = {
            "type": "string",
            "enum": ["off", "moderate", "strict"],
            "description": "Brave: safe search filter (default: moderate)",
        }

    # Shared params (appear when any non-direct backend is available)
    if has_tavily or has_brave:
        properties["country"] = {
            "type": "string",
            "description": (
                "Country filter (Tavily: full name, Brave: 2-letter code)"
                if has_tavily and has_brave
                else "Tavily: boost results from country (full name)"
                if has_tavily
                else "Brave: 2-letter country code"
            ),
        }

    if len(backends) >= 2:
        properties["backend"] = _backend_property(backends, _SEARCH_BACKEND_DESCRIPTIONS)

    return ToolDefinition(
        name="web_search",
        description=_search_description(backends),
        parameters={"type": "object", "properties": properties, "required": ["query"]},
        source=_EXECUTOR_SOURCE,
        category="web",
        read_only=True,
        content_trust="untrusted",
        timeout_seconds=_TOOL_TIMEOUT_SECONDS,
    )


# ---------------------------------------------------------------------------
# Tavily-only tools
# ---------------------------------------------------------------------------


def _build_web_crawl(has_tavily_fetch: bool) -> ToolDefinition:
    desc = (
        "Crawl a website starting from a URL. Extracts content from pages "
        "with configurable depth and breadth."
    )
    if has_tavily_fetch:
        desc += " Uses Tavily's native crawler when fetch_backend=tavily; otherwise the in-tree DIY orchestrator."
    return ToolDefinition(
        name="web_crawl",
        description=desc,
        parameters={
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Root URL to begin crawl"},
                "max_depth": {
                    "type": "integer",
                    "description": "How deep to crawl (1-5, default: 1)",
                },
                "max_breadth": {
                    "type": "integer",
                    "description": "Max links per level (1-500, default: 20)",
                },
                "limit": {
                    "type": "integer",
                    "description": "Total pages to process (default: 50)",
                },
                "instructions": {
                    "type": "string",
                    "description": "Natural language instructions for the crawler",
                },
                "extract_depth": {
                    "type": "string",
                    "enum": ["basic", "advanced"],
                    "description": "Extraction depth (default: basic)",
                },
            },
            "required": ["url"],
        },
        source=_EXECUTOR_SOURCE,
        category="web",
        read_only=True,
        content_trust="untrusted",
        timeout_seconds=120,
    )


def _build_web_map(has_tavily_fetch: bool) -> ToolDefinition:
    desc = (
        "Map a website's structure. Returns a list of URLs found starting "
        "from the base URL. Useful for discovering site structure before crawling."
    )
    if has_tavily_fetch:
        desc += " Uses Tavily's native mapper when fetch_backend=tavily; otherwise sitemap.xml + first-page link enumeration."
    return ToolDefinition(
        name="web_map",
        description=desc,
        parameters={
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "Root URL to map"},
                "max_depth": {
                    "type": "integer",
                    "description": "Mapping depth (1-5, default: 1)",
                },
                "max_breadth": {
                    "type": "integer",
                    "description": "Links per level (1-500, default: 20)",
                },
                "limit": {
                    "type": "integer",
                    "description": "Total pages to map (default: 50)",
                },
                "instructions": {
                    "type": "string",
                    "description": "Natural language instructions for the mapper",
                },
            },
            "required": ["url"],
        },
        source=_EXECUTOR_SOURCE,
        category="web",
        read_only=True,
        content_trust="untrusted",
        timeout_seconds=150,
    )


def _build_web_research() -> ToolDefinition:
    return ToolDefinition(
        name="web_research",
        description=(
            "Perform comprehensive research on a topic. Uses multiple searches "
            "and source analysis to produce a detailed report."
        ),
        parameters={
            "type": "object",
            "properties": {
                "input": {"type": "string", "description": "Research task description"},
                "model": {
                    "type": "string",
                    "enum": ["mini", "pro", "auto"],
                    "description": (
                        "Research depth: 'mini' for narrow tasks, 'pro' for broad, "
                        "'auto' selects automatically (default: auto)"
                    ),
                },
            },
            "required": ["input"],
        },
        source=_EXECUTOR_SOURCE,
        category="web",
        read_only=True,
        content_trust="untrusted",
        timeout_seconds=300,
    )


# ---------------------------------------------------------------------------
# Description helpers
# ---------------------------------------------------------------------------


def _search_description(backends: list[str]) -> str:
    if not backends:
        return "Search the web. No search backend is active; calls report an error."
    if len(backends) == 1:
        description = (
            "Search the web for information using the "
            f"{backends[0]} backend ({_SEARCH_BACKEND_DESCRIPTIONS.get(backends[0], backends[0])})."
        )
    else:
        description = (
            "Search the web for information. Backends are tried in priority order "
            f"({', '.join(backends)}); the next one answers when a backend fails, "
            "finds nothing or cannot run on the executor."
        )
    if "tavily" in backends:
        description += (
            " For Tavily, prefer include_domains/exclude_domains over site: operators in the query."
            " Keep the query focused on the subject itself rather than search syntax."
            " For exact identifiers, prefer shorter queries and use exact_match when appropriate."
            " Use country only with topic='general'."
        )
    return description
