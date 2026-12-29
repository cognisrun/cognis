"""Pagination detection and site-chrome trimming in web document extraction."""

from __future__ import annotations

from cognis.tools.executor.web.backends.formatting import build_fetch_tool_result
from cognis.tools.executor.web.extraction import extract_document

_PARAGRAPHS = "".join(
    f"<p>Trivia item {index}: the crew rebuilt the winter set twice because the snow "
    "machine melted the painted backdrop, and the lead rode the same horse in every take.</p>"
    for index in range(1, 9)
)


def _metadata_lines(html: str, url: str) -> list[str]:
    document = extract_document(html, url=url)
    result = build_fetch_tool_result(
        url=url, content=document.content, metadata={"extracted_document": document.as_dict()}
    )
    header = result.output.split("[[page:1]]", 1)[0]
    return [line.strip() for line in header.splitlines()]


def test_rel_next_link_is_reported_as_the_next_page() -> None:
    html = f"""<html><head><title>Notes</title>
      <link rel="next" href="/notes/archive/2/"></head>
      <body><article><h1>Notes</h1>{_PARAGRAPHS}</article></body></html>"""

    document = extract_document(html, url="https://example.org/notes/archive/")

    assert document.next_page_url == "https://example.org/notes/archive/2/"
    assert document.page_count is None


def test_numbered_page_list_reports_position_count_and_next_page() -> None:
    pages = "".join(f'<a href="?page={number}">{number}</a>' for number in range(2, 15))
    html = f"""<html><head><title>Trivia</title></head><body>
      <article><h1>Trivia</h1>{_PARAGRAPHS}</article>
      <div class="box-pagination"><span class="current">1</span>{pages}
        <a href="?page=2">další</a></div></body></html>"""
    url = "https://example.org/film/42-sample/trivia/"

    lines = _metadata_lines(html, url)

    assert "Pages: 1 of 14" in lines
    assert f"Next page: {url}?page=2" in lines
    # Reported ahead of the long descriptive fields, so truncation keeps it.
    assert lines.index("Pages: 1 of 14") < lines.index("Title: Trivia")


def test_later_page_reports_its_own_position() -> None:
    pages = "".join(f'<a href="/blog/page/{number}/">{number}</a>' for number in (1, 2, 4, 5))
    html = f"""<html><head><title>Blog</title></head><body>
      <article><h1>Blog</h1>{_PARAGRAPHS}</article>
      <nav aria-label="Pagination">{pages}<a href="/blog/page/4/" aria-label="Next page">›</a>
      </nav></body></html>"""

    document = extract_document(html, url="https://example.org/blog/page/3/")

    assert document.current_page == 3
    assert document.page_count == 5
    assert document.next_page_url == "https://example.org/blog/page/4/"


def test_sliding_page_window_leaves_the_total_unknown() -> None:
    pages = "".join(f'<a href="?page={number}">{number}</a>' for number in (5, 6, 8, 9))
    html = f"""<html><head><title>Forum</title></head><body>
      <article><h1>Forum</h1>{_PARAGRAPHS}</article>
      <ul class="pagination">{pages}<li class="active"><span>7</span></li>
        <a href="?page=8">Next</a></ul></body></html>"""

    document = extract_document(html, url="https://example.org/forum/thread?page=7")

    assert document.current_page == 7
    assert document.page_count is None
    assert document.next_page_url == "https://example.org/forum/thread?page=8"


def test_elided_pager_reports_the_last_page_as_total() -> None:
    html = f"""<html><head><title>Forum</title></head><body>
      <article><h1>Forum</h1>{_PARAGRAPHS}</article>
      <div class="pager"><a href="?page=1">1</a> … <a href="?page=4">4</a>
        <span class="current">5</span><a href="?page=6">6</a> … <a href="?page=40">40</a>
      </div></body></html>"""

    document = extract_document(html, url="https://example.org/forum/thread?page=5")

    assert (document.current_page, document.page_count) == (5, 40)
    assert document.next_page_url == "https://example.org/forum/thread?page=6"


def test_pager_with_trailing_gap_leaves_the_total_unknown() -> None:
    pages = "".join(f'<a href="?page={number}">{number}</a>' for number in range(1, 6))
    html = f"""<html><head><title>Forum</title></head><body>
      <article><h1>Forum</h1>{_PARAGRAPHS}</article>
      <div class="pager">{pages} … <a href="?page=4">Next</a></div></body></html>"""

    document = extract_document(html, url="https://example.org/forum/thread?page=3")

    assert document.current_page == 3
    assert document.page_count is None
    assert document.next_page_url == "https://example.org/forum/thread?page=4"


def test_next_link_beyond_the_shown_pages_leaves_the_total_unknown() -> None:
    pages = "".join(f'<a href="?page={number}">{number}</a>' for number in range(2, 6))
    html = f"""<html><head><title>Forum</title></head><body>
      <article><h1>Forum</h1>{_PARAGRAPHS}</article>
      <div class="pager"><a href="?page=1">1</a>{pages}
        <a href="?page=6" rel="next">Next</a></div></body></html>"""

    document = extract_document(html, url="https://example.org/forum/thread?page=5")

    assert document.current_page == 5
    assert document.page_count is None


def test_opaque_next_link_from_the_highest_shown_page_leaves_the_total_unknown() -> None:
    pages = "".join(f'<a href="?page={number}">{number}</a>' for number in range(1, 5))
    html = f"""<html><head><title>Feed</title></head><body>
      <article><h1>Feed</h1>{_PARAGRAPHS}</article>
      <div class="pagination">{pages}<span class="current">5</span>
        <a href="?cursor=c2Vjb25k">Next</a></div></body></html>"""

    document = extract_document(html, url="https://example.org/feed?page=5")

    assert document.current_page == 5
    assert document.page_count is None
    assert document.next_page_url == "https://example.org/feed?cursor=c2Vjb25k"


def test_huge_page_marker_is_ignored() -> None:
    html = f"""<html><head><title>Feed</title></head><body>
      <article><h1>Feed</h1>{_PARAGRAPHS}</article>
      <div class="pagination"><a href="?page=1">1</a><a href="?page=2">2</a>
        <span class="current">{"9" * 40}</span><span class="active">²</span></div></body></html>"""

    document = extract_document(html, url="https://example.org/feed")

    assert "Trivia item 8" in document.content
    assert (document.current_page, document.page_count) == (1, 2)


def test_malformed_next_link_does_not_break_extraction() -> None:
    html = f"""<html><head><title>Notes</title>
      <link rel="next" href="http://[broken/notes/2"></head>
      <body><article><h1>Notes</h1>{_PARAGRAPHS}</article>
      <a rel="next" href="/notes/2">Older</a></body></html>"""

    document = extract_document(html, url="https://example.org/notes/")

    assert "Trivia item 8" in document.content
    assert document.next_page_url == "https://example.org/notes/2"


def test_document_without_pagination_reports_none() -> None:
    html = f"""<html><head><title>Single</title></head><body>
      <nav><a href="/">Home</a><a href="/about">About</a></nav>
      <article><h1>Single</h1>{_PARAGRAPHS}</article></body></html>"""

    document = extract_document(html, url="https://example.org/single?page=3")

    assert (document.next_page_url, document.current_page, document.page_count) == (
        None,
        None,
        None,
    )
    assert not [
        line for line in _metadata_lines(html, "https://example.org/single") if "Page" in line
    ]


def test_site_chrome_does_not_precede_the_content() -> None:
    menu = "".join(
        f'<li><a href="/section/{index}">Section {index} with a long menu label</a></li>'
        for index in range(30)
    )
    languages = "".join(
        f'<a href="/{code}/" hreflang="{code}">{name}</a>'
        for code, name in (("en", "English"), ("de", "Deutsch"), ("sk", "Slovensky"))
    )
    streaming = "".join(
        f'<li><a href="/stream/{index}">Streaming service {index}</a></li>' for index in range(12)
    )
    pages = "".join(f'<a href="?page={number}">{number}</a>' for number in range(2, 15))
    items = "".join(
        f'<div class="item"><h3>Item {index}</h3><p>Trivia item {index}: the crew rebuilt the '
        "winter set twice because the snow machine melted the painted backdrop.</p></div>"
        for index in range(1, 9)
    )
    # The page's main element wraps the chrome and the trivia items alike.
    html = f"""<html><head><title>Trivia</title></head><body><main class="page">
      <header class="site-header"><div class="lang-switcher">{languages}</div>
        <nav class="main-menu"><ul>{menu}</ul></nav></header>
      <div role="menubar"><ul>{menu}</ul></div>
      <h2>Trivia</h2>{items}
      <div class="box-pagination"><span class="current">1</span>{pages}
        <a href="?page=2">další</a></div>
      <div class="column-side"><ul>{streaming}</ul></div>
      <footer><nav><ul>{menu}</ul></nav><p>Site footer text</p></footer>
    </main></body></html>"""
    url = "https://example.org/film/42-sample/trivia/"

    document = extract_document(html, url=url)

    assert document.content.lstrip().startswith("## Trivia")
    assert "Section 3 with a long menu label" not in document.content
    assert "Deutsch" not in document.content
    assert "Trivia item 8" in document.content
    assert (document.current_page, document.page_count) == (1, 14)
    assert document.next_page_url == f"{url}?page=2"
