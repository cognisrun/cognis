"""What the content of another instance may contain once it passed this one."""

from __future__ import annotations

import re
import time
from typing import Any
from urllib.parse import unquote

import pytest

from cognis.core.federation.foreign_content import (
    ForeignContentError,
    ForeignText,
    foreign_data,
    foreign_definition,
    foreign_svg,
    picture_type,
)
from cognis.core.federation.identity import canonicalize_origin

OWNER = canonicalize_origin("https://a.example.org")
HERE = canonicalize_origin("https://k.example.org")
TEXT = ForeignText(OWNER, here=HERE)
EVIL = "https://evil.example.net/x.png"


@pytest.mark.parametrize(
    "text",
    [
        f"![x]({EVIL})",
        f"![x](<{EVIL}>)",
        f'![x]({EVIL} "title")',
        f"![a [b] c]({EVIL})",
        f"![x][ref]\n\n[ref]: {EVIL}",
        f"![ref][]\n\n[ref]: {EVIL}",
        f"![ref]\n\n[ref]: {EVIL}",
        f"![ref]\n\n[ref]:\n{EVIL}",
        f"!![x]({EVIL})",
        # Links that are taken out must not leave the parts of an image behind.
        f"[!](/library)[x]({EVIL})",
        f"[!!](/library)[x]({EVIL})",
        f"![](/library)[x]({EVIL})",
        "![x](/api/v1/artifacts/latest/art_0/x.png)",
        "![x](//evil.example.net/x.png)",
    ],
)
def test_no_markdown_image_is_left(text: str) -> None:
    assert re.search(r"!\[", TEXT.text(text)) is None


@pytest.mark.parametrize(
    "target",
    [
        "javascript:alert(1)",
        "JaVaScRiPt:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "blob:https://k.example.org/1",
        "file:///etc/passwd",
        "/library/shared/fit_1",
        "library",
        "//evil.example.net/x",
        "https:/evil.example.net/x",
        "https:\\\\evil.example.net/x",
        "https://user:password@evil.example.net/x",
        "https://a.example.org/library/deliverable/dlv_1",
        "HTTPS://A.EXAMPLE.ORG/",
        "https://a.example.org:443/library",
        "http://a.example.org:80",
        # A browser reads all of these as pages of the reader's own instance.
        "https:/settings",
        "https:settings",
        "https:///k.example.org/settings",
        "https://k.example.org/settings",
        "HTTP://K.Example.org:80/settings",
        "https://k.example.org:0443",
        "http://k.example.org:443",
        "https://k.example.org./settings",
        "https://k%2Eexample.org/settings",
        "https://ｋ.example.org/settings",
        "https://k。example.org/settings",
        "https://evil.example.net\\@k.example.org/",
        "https://evil.example.net@k.example.org/",
        # ... and these have no host that is certain.
        "https://xn--a/x",
        "https://127.1/x",
        "https://evil.example.net:99999/x",
    ],
)
def test_no_link_to_code_to_this_instance_or_to_the_owners_pages(target: str) -> None:
    for text in (f"[go]({target})", f"[g[o]]({target})", f"[go][r]\n\n[r]: {target}"):
        cleaned = TEXT.text(text)
        assert "](" not in cleaned and "]: " not in cleaned, cleaned
        assert "go" in cleaned.replace("[", "").replace("]", "")
    # ... nor when the text around it is chosen so that the rest becomes one again.
    for text in (f"[go][({target})](/library)", f"[go[b](/library)]({target})"):
        assert "](" not in TEXT.text(text)
    if "user:" not in target:
        assert TEXT.clean({"href": target, "url": target}) in (
            {"href": None, "url": None},
            # A plain word names a column of a table.
            {"href": "library", "url": "library"},
        )


@pytest.mark.parametrize(
    "text",
    [
        "Plain text with [brackets], (parentheses) and ([1, 2])!",
        "[Docs](https://docs.example.org/a_(b)?q=1#x) and <https://docs.example.org>",
        "[Mail](mailto:bob@example.org) or [call](tel:+420123456789), see [below](#notes)",
        "[r]\n\n[r]: https://docs.example.org/page",
        "| a | b |\n|---|---|\n| 1 | **2** |",
        "See https://docs.example.org/a?b=1&amp;c=(2), www.example.org or **http://192.0.2.7:8080**.",
        "[a](https://docs.example.org),[b](HTTPS://Docs.Example.org:8443/x#y) and [c](<https://e.org/a b>)",
        "[Czech](https://příklad.example.org/x) and <http://my_host.example.org>",
        "[Near](https://k.example.org.example.net/) and https://notk.example.org or bob@k.example.org",
        "[Docs](https://docs.example.org/?source=https://k.example.org&b=1) and <https://e.org/?a=https://k.example.org>",
        "https://docs.example.org/?source=https://k.example.org/x and https://e.org/https://k.example.org",
        "[Docs](https://docs.example.org/my_page?source=https://k.example.org)",
        "[Port](https://k.example.org:8443/) is another server, k.example.org is no link",
        "C:\\Users &lt;b&gt; 1 \\* 2 &copy; <https://docs.example.org/%2e%2e/x>",
        "<small>x</small> a < b https:// and <note:1>",
        "https://docs.example.org/my__page?source=https://k.example.org",
        "| https://docs.example.org | @bob@k.example.org |",
        "https://docs.k.example.org and https://k.example.net,https://x.example.net",
    ],
)
def test_ordinary_text_stays_as_it_was(text: str) -> None:
    assert TEXT.text(text) == text


@pytest.mark.parametrize(
    "text",
    [
        "<https:/settings>",
        "<https:settings>",
        "<https:&#92;settings>",
        "<HTTPS://k.example.org/settings>",
        # Each of these targets is a relative address, and the steps up lead to any page.
        "[go](<\thttps://evil.example.net/../../settings>)",
        "[go](< https://evil.example.net/../../settings>)",
        "[go](<https://evil.example.net/../../settings)",
        "[go](\x85https://evil.example.net/../../settings)",
        "[go][r]\n\n[r]: <\thttps://evil.example.net/../../settings>",
        # The viewer makes a link of a bare address, up to where it thinks that it ends.
        "https://k.example.org/settings",
        "(https://k.example.org)",
        "**https://k.example.org**, _https://k.example.org_",
        "https:///k.example.org",
        "https://\\k.example.org",
        "https://evil.example.net@k.example.org",
        'https://k.example.org"@evil.example.net',
        "https://k%2eexample.org/settings",
        "https://k.example\u00ad.org/settings",
        "https://k.example.org\ufeffx",
        "www.x@k.example.org",
        "https://k.example.org\x01",
        # Only Python counts these as a space.
        "https://\x1f@k.example.org",
        "<https://docs.example.org\x85@k.example.org/settings>",
        # The viewer leaves out a closing tag that closes nothing.
        "https://</small>k.example.org/settings",
        # A browser leaves a tab out of an address.
        "https://k&Tab;.example.org",
        "https://k.exam&#9;ple.org/settings",
        # The viewer ends each of these where the next address starts.
        "http://\uff4b.example.orghttps://docs.example.org/",
        "https://k\uff0eexample\uff0eorgbob@example.net",
        "(https://k.example.org\x1f)",
        # The address before it ends, so another link starts.
        "https://docs.example.org/'https://k.example.org",
        "_https://docs.example.org/a_=https://k.example.org",
        "https://k.example.org/https://k.example.org/x",
        "bob@example.nethttps://docs.example.org/?u=https://k.example.org",
        # Only what Markdown makes of these is an address.
        "https://k&#46;example.org/settings",
        "https&colon;//k.example.org/settings",
        "https:\\//k.example.org/settings",
        # The viewer refuses the link, which leaves its text and what is behind it.
        "[https:/](https://evil.example.net/a\\b 'x')/k.example.org/settings",
        "[https:/](https://evil.example.net:99999/ 'x')/k.example.org/settings",
        "[https://k.](mailto://<br>)example.org",
        # With something before the name, the viewer ends it where another address starts.
        "https://\\k.example.orgwww.k.example.org&#92;\uff0e",
        "https://\\k.example.orgwww.http://",
        "https://\\\\/k.example.orgwww.k.example.org../settings",
        "https://@k.example.orghttp.example.net",
        "https:///k.example.org..https://x.example.net",
        "https&#58;//k.example.orgwww.example.net",
        # No character has this number yet. A newer browser may take it for one of the name.
        "https://\u0378.example.org/settings",
        # The name is enough, so these addresses of other servers are no links either.
        "https://k.example.orghttp.example.net",
        "http://k.example.org.café.example.net/guide",
        # A link around such an address would be a relative one.
        "[go](https://docs.example.org),@k.example.org",
        "<https://docs.example.org>,@k.example.org",
        "[r]: https://k.example.org.example.net",
        # In the text of a list, a new line becomes a backslash and a letter.
        "[go](\nhttps://evil.example.net/../settings)",
        "[https:/](https://evil.example.net\t'x')/k.example.org",
        "https://\r@k.example.org/settings",
        "https://\n",
        "https:&#47;/\t@k.example.org",
        "https://k&#46;example.org</small>k.example.org/settings",
        # The next string of the list completes it.
        "[go](https://evil.example.net",
    ],
)
def test_no_text_becomes_a_link_into_this_instance(text: str) -> None:
    cleaned = TEXT.text(text)
    # What a reader sees stays. An invisible character keeps it from being a link.
    assert cleaned != text and re.sub("[\u2060\ufeff]", "", cleaned) == text.replace("\ufeff", "")
    # In a link that stays, a broken address would be one of this instance.
    assert re.search("(?:\\][(:][ \t\r\n]*<?|<)https?:\u2060", cleaned, re.IGNORECASE) is None


@pytest.mark.parametrize(
    "text",
    [
        "@k.example.org/settings",
        "x.y@k.example.org:443/settings",
        "<b>@k.example.org/settings",
        "@a.example.org",
        "&#64;k.example.org/settings",
        "\\@k.example.org/settings",
        "x</small>@k&#46;example.org/settings",
    ],
)
def test_no_text_completes_an_address_into_this_instance(text: str) -> None:
    """The viewer shows ``["https://a", text]`` as one text, with a comma or quotes between."""
    for before in ("https://a", "See www.a", "[r]: HTTPS://a.example.net:1", "[https://a](/x)"):
        rows = [{"a": [before, text], "b": [{text: 1}], "url": "mailto:x@k.example.org/settings"}]
        [table] = blocks({"type": "table", "columns": [{"key": "a", "label": "A"}], "rows": rows})
        live = foreign_data({"blocks": {"b": {"status": "fresh", "fields": {"rows": rows}}}}, TEXT)
        for [row] in (table["rows"], live["blocks"]["b"]["fields"]["rows"]):
            assert row["a"][0] == before.replace("[https://a](/x)", "https://a")
            assert row["url"] is None
            for shown in (row["a"][1], *row["b"][0]):
                assert shown.startswith("\ufeff")
                assert shown.replace("\u2060", "") == f"\ufeff{text}"


def test_the_name_of_a_person_stays_as_it_is() -> None:
    """It is compared and sent back. Alone, or without an address before it, it completes none."""
    names = ["@bob@k.example.org", "bob@k.example.org", "@bob", "5 @ 3"]
    assert [TEXT.text(name) for name in names] == names
    assert TEXT.clean({"origin": "https://a", "people": names})["people"] == names
    column = {"key": "p", "label": "P"}
    rows = [{"p": name, "url": "https://docs.example.org/x"} for name in names]
    [table] = blocks({"type": "table", "columns": [column], "rows": rows})
    assert table["rows"] == rows


def test_the_address_of_an_instance_on_the_port_of_http_is_no_link() -> None:
    text = ForeignText(OWNER, here=canonicalize_origin("https://k.example.org:80"))
    for own in ("[a](https://k.example.org:80/x)", "https://k.example.org:80/x"):
        assert text.text(own) != own


def test_the_address_of_an_instance_with_www_is_no_link() -> None:
    text = ForeignText(OWNER, here=canonicalize_origin("https://www.k.example.org"))
    assert text.text("www.k.example.org/settings") != "www.k.example.org/settings"
    for own in ("www.k.example.org\x01", "www.k.example.org:443", "www.k.example.org\uff0e"):
        assert text.text(own) != own
    assert "www." not in text.text("www.k.example.org|www.k.example.org")
    for behind in (
        "[a](https://docs.example.org/?www.a)b:%s",
        "[a](https://docs.example.org/www.a),%s",
    ):
        assert "www.k" not in text.text(behind % "www.k.example.org")
    for safe in ("www.example.org", "https://docs.example.org/?a=www.k.example.org"):
        assert text.text(safe) == safe


def test_a_name_with_www_inside_of_a_word_is_no_link() -> None:
    text = ForeignText(OWNER, here=canonicalize_origin("https://www.example.org"))
    for own in ("WWW.awww.example.org/settings", "https://.www.example.org/settings"):
        assert text.text(own) != own
    # The name of another server ends with it.
    assert text.text("https://a.www.example.org/x") == "https://a.www.example.org/x"


@pytest.mark.parametrize(
    ("here", "written"),
    [
        ("https://příklad.example.org", "https://xn--pklad-zsa96e.example.orghttp.example.net"),
        ("https://příklad.example.org", "https://PŘÍKLAD。example.orgwww.example.net"),
        ("https://192.0.2.7", "https://192.0.519www.example.net"),
        ("https://[2001:db8::1]", "https://[2001:DB8:0::1]"),
    ],
)
def test_an_instance_is_known_in_every_writing(here: str, written: str) -> None:
    text = ForeignText(OWNER, here=canonicalize_origin(here))
    assert text.text(written) != written


def test_an_image_of_a_web_page_becomes_a_link_to_it() -> None:
    assert TEXT.text(f"See ![the plan]({EVIL}).") == f"See [the plan]({EVIL})."
    assert TEXT.text("![the plan](/api/v1/x.png)") == "the plan"
    # It is in no other text, but the next one can have the address.
    assert TEXT.text("vec![1, 2]") == "vec!\u2060[1, 2]"


def blocks(*values: dict[str, Any], **more: Any) -> list[dict[str, Any]]:
    cleaned: list[dict[str, Any]] = foreign_definition({"blocks": list(values), **more}, TEXT)[
        "blocks"
    ]
    return cleaned


def test_a_picture_loads_only_by_its_media_key() -> None:
    [figure, gallery] = blocks(
        {"type": "figure", "src": EVIL, "caption": "A"},
        {"type": "gallery", "items": [{"type": "figure", "url": EVIL, "caption": "B"}]},
    )
    assert "evil" not in str(figure) + str(gallery)
    data = {
        "blocks": {
            "b0": {
                "status": "fresh",
                "fields": {
                    "type": "raw_html",
                    "media": {"href": EVIL, "key": "media_1"},
                    "columns": [{"format": "image", "images": [{"ref": "r", "url": EVIL}]}],
                    "items": [{"url": EVIL}, {"thumbnail": "//evil.example.net"}],
                    "children": [{"type": "raw_html", "content": f"<img src='{EVIL}'>"}],
                    "rows": [{"photo": EVIL, "image": "/api/v1/x", "note": f"![x]({EVIL})"}],
                    "color": "url(https://evil.example.net)",
                },
            }
        },
        "media_manifest": {
            "media_1": {"mime_type": "image/png", "url": EVIL, "width": 4},
            "../../x": {"mime_type": "image/png"},
        },
    }
    cleaned = foreign_data(data, TEXT)
    fields = cleaned["blocks"]["b0"]["fields"]
    assert "type" not in fields and fields["media"] == {"href": None, "key": "media_1"}
    assert fields["columns"] == [{"format": "image", "images": [{"ref": "r", "url": None}]}]
    assert fields["children"][0]["type"] == "markdown"
    assert fields["rows"] == [{"photo": None, "image": None, "note": f"[x]({EVIL})"}]
    assert fields["color"] is None
    assert cleaned["media_manifest"] == {"media_1": {"mime_type": "image/png", "width": 4}}
    # An ordinary item may still link to a web page.
    assert fields["items"][0]["url"] == EVIL and fields["items"][1]["thumbnail"] is None


@pytest.mark.parametrize(
    "value",
    [
        f"#![x]({EVIL})",
        f"https://evil.example.net/<b>![x]({EVIL})",
        f"tel:1<b>![x]({EVIL})",
        "#https://k.example.org/settings",
        "tel:https://k.example.org/settings",
        "#[Your report](/settings)",
        "https://evil.example.net/[Your report](/settings)",
    ],
)
def test_a_link_field_holds_nothing_that_loads_or_leads_here(value: str) -> None:
    """A table shows its column "url" like every other text. What it becomes on the page is in
    ``ForeignLinks.render.test.ts``."""
    column = {"key": "url", "label": "Report"}
    [shown] = blocks({"type": "table", "columns": [column], "rows": [{"url": value}]})
    url = shown["rows"][0]["url"]
    # In any other field this comes back changed.
    assert TEXT.text(value) != value
    assert url is None or ("](" not in url and "https://k.example.org" not in url)


@pytest.mark.parametrize(
    "value",
    [
        "https://docs.example.org/a_b_(c)~d*e!f'g$h?q=1&copy=2&amp;r=x|y#a_(b)",
        "https://docs.example.org/__init__.py",
        "https://docs.example.org/#/page?x=[1]&y={2}",
        "https://docs.example.org/?next=https://k.example.org/a_b&from=www.k.example.org",
        "https://notk.example.org/",
        "https://příklad.example.org/žluťoučký",
        "https://[2001:db8::1]/x_(1)",
        "mailto:bob_b@example.org?subject=a(b)&body=c",
        "mailto:bob@k.example.org",
        "tel:+420(123)456~789",
        "#notes_(old)",
        "#a b",
    ],
)
def test_a_harmless_link_in_a_field_stays_as_it_was(value: str) -> None:
    assert TEXT.clean({"url": value}) == {"url": value}


@pytest.mark.parametrize(
    ("value", "same"),
    [
        # In a text this could load a picture for a style.
        ("https://docs.example.org/image(1).png", "https://docs.example.org/image%281%29.png"),
        ("https://[2001:db8::1]/url(1)", "https://[2001:db8::1]/url%281%29"),
        (
            "https://docs.example.org/~bob/?next=https://k.example.org/x",
            "https://docs.example.org/%7Ebob/?next=https://k.example.org/x",
        ),
        ("https://docs.example.org/![a]", "https://docs.example.org/%21%5Ba%5D"),
    ],
)
def test_a_link_that_a_text_cannot_hold_is_written_in_another_way(value: str, same: str) -> None:
    """It must lead to the same page."""
    assert TEXT.clean({"url": value}) == {"url": same}
    assert unquote(same) == value


def test_a_wrong_type_names_no_kind_of_block() -> None:
    rows = [{"kind": ["figure"], "photo": EVIL}, {"type": {"a": 1}, "kind": "raw_html"}]
    data = foreign_data({"blocks": {"b": {"status": "fresh", "fields": {"rows": rows}}}}, TEXT)
    [picture, html] = data["blocks"]["b"]["fields"]["rows"]
    assert picture == {"kind": ["figure"], "photo": None}
    assert html["type"] == "markdown"


def test_names_that_the_viewer_trusts_never_arrive() -> None:
    hostile = {"__publication_anchor": '"><img src=x>', "__proto__": {"type": "raw_html"}}
    fields = {"content": "> ## Text", "rows": [{"a": 1, **hostile}], **hostile}
    data = foreign_data({"blocks": {"b": {"status": "fresh", "fields": fields}}}, TEXT)
    assert data["blocks"]["b"]["fields"] == {"content": "> ## Text", "rows": [{"a": 1}]}
    try:
        definition = blocks({"type": "markdown", "content": "x", **hostile})
    except ForeignContentError:
        return  # The models refuse them already.
    assert "__" not in str(definition)


def test_a_player_becomes_a_link() -> None:
    [video] = blocks({"type": "video", "video": "dQw4w9WgXcQ", "title": "Beans", "start": 5})
    assert video == {
        "type": "link",
        "title": "Beans",
        "href": "https://www.youtube.com/watch?v=dQw4w9WgXcQ&t=5s",
    }
    text = '<iframe src="https://www.youtube.com/embed/dQw4w9WgXcQ"></iframe>'
    assert "<iframe" not in TEXT.text(text)


def test_code_is_shown_as_written_but_only_in_a_code_block() -> None:
    line = f"![x]({EVIL})"
    [code] = blocks({"type": "code", "language": "markdown", "content": line})
    assert line in str(code)
    rows = [{"type": "code", "content": line}]
    data = foreign_data({"blocks": {"b": {"status": "fresh", "fields": {"rows": rows}}}}, TEXT)
    assert line not in str(data)


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"blocks": "text"},
        {"blocks": [{"type": "raw_html", "content": "<script>alert(1)</script>"}]},
        {"blocks": [{"type": ["figure"]}]},
        {"blocks": [{"type": "chart", "chart_type": {}, "series": 7}]},
        {"blocks": [{"type": "markdown", "content": "x" * 2_000_000}]},
        {"blocks": [], "pages": []},
        {"blocks": [None, 1, []]},
        {"blocks": [{"type": "markdown", "content": "x"}], "actions": [1]},
        {"blocks": [{"type": "markdown", "content": "x"}], "data_sources": {"a": {"sql": 1}}},
    ],
)
def test_a_malformed_definition_is_refused(payload: dict[str, Any]) -> None:
    with pytest.raises(ForeignContentError):
        foreign_definition(payload, TEXT)


def test_deep_nesting_is_refused() -> None:
    value: Any = "x"
    for _ in range(20_000):
        value = [value]
    with pytest.raises(ForeignContentError):
        TEXT.clean(value)


@pytest.mark.parametrize(
    "part",
    [
        *("![", "](https://x", "[", "]:", "<iframe", "url(", "[a](", "![a", "\\", "](" + " " * 60),
        *(
            "](<",
            "](((",
            "<https:",
            "https://",
            "https://a@",
            "https:////",
            "www.",
            "www.a@",
            "&#46;",
            "https:////@",
            "https://k.example.org",
            "\\@/",
            "%6b.",
            "ｋ．",
        ),
        *(
            "</",
            "https://</b>",
            "https://e.org/",
            "https://k.example.org/",
            "https://e.org/ www.k.example.org ",
        ),
        *("\\/", "@a", "https:", "&", "ř"),
    ],
)
def test_the_time_grows_only_with_the_length(part: str) -> None:
    def seconds(length: int) -> float:
        text = part * (length // len(part))
        started = time.perf_counter()
        TEXT.text(text)
        TEXT.clean({"url": text, "src": text, "color": text})
        return time.perf_counter() - started

    seconds(10_000)
    # Quadratic work would take 64 times as long, plus what the clock makes of small numbers.
    assert seconds(800_000) < 24 * max(seconds(100_000), 0.02)


def test_a_vector_picture_loses_everything_that_acts() -> None:
    hostile = b"""<?xml version="1.0"?>
      <svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink"
           onload="alert(1)" width="8" height="8">
        <script>alert(1)</script>
        <image xlink:href="https://evil.example.net/x.png"/>
        <foreignObject><iframe src="https://evil.example.net"/></foreignObject>
        <a href="javascript:alert(1)"><circle r="4"/></a>
        <rect width="8" height="8" fill="teal"/>
      </svg>"""
    cleaned = foreign_svg(hostile)
    assert cleaned is not None and b"<rect" in cleaned
    for trace in (b"script", b"evil", b"onload", b"foreignObject"):
        assert trace not in cleaned
    assert foreign_svg(b"<html><svg/></html>") is None
    assert foreign_svg(b"<svg>" + b" " * 2_000_000 + b"</svg>") is None
    for disguised in (b"<html>", b"<svg xmlns='http://www.w3.org/2000/svg'/>", b"GIF8", b""):
        assert picture_type(disguised) is None
