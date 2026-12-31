"""An instance that reads documents from an owner who is out to harm it.

The recipient's instance is a complete application. The owner is a bare TLS server that
answers whatever the test wants.
"""

from __future__ import annotations

import asyncio
import json
import ssl
import tracemalloc
from collections.abc import AsyncIterator
from contextlib import AsyncExitStack
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest

import cognis.core.federation.item_requests as item_requests
import cognis.core.federation.shared_documents as shared_documents
from cognis.core.federation.identity import canonicalize_origin
from tests.unit.federation_documents_env import DOCUMENT, HostileOwner, Person, png, respond
from tests.unit.test_federation_transport import Authority
from tests.unit.test_federation_two_instances import (
    Application,
    eventually,
    private_database,
    trust,
)

both_databases = pytest.mark.parametrize("backend", ["sqlite", "postgres"])


@pytest.fixture
async def owner(
    backend: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[HostileOwner, Person, str]]:
    """The hostile owner, bob, and the ID of a document that bob accepted from them."""
    authority = Authority(tmp_path)
    trust(monkeypatch, authority)
    async with AsyncExitStack() as stack:
        context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        context.load_cert_chain(authority.issue("a.example.org"))
        hostile = HostileOwner()
        server = await asyncio.start_server(hostile.handle, "127.0.0.1", 0, ssl=context)
        stack.callback(server.close)
        port = server.sockets[0].getsockname()[1]
        hostile.origin = canonicalize_origin(f"https://a.example.org:{port}")
        monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path / "b"))
        if backend == "postgres":
            url = await stack.enter_async_context(private_database())
            monkeypatch.setenv("DATABASE_URL", url)
        home = Application("b", "bob", authority, monkeypatch)
        await stack.enter_async_context(home.running())
        bob = await Person(home, "bob").move_in()
        item_id = await hostile.share_with(bob, "fgr_1", "Report")
        yield hostile, bob, item_id
        await home.federation.runtime.client.aclose()


def definition(*blocks: dict[str, Any], **more: Any) -> dict[str, Any]:
    return {
        "deliverable_id": DOCUMENT,
        "title": "Report",
        "rich_payload": {"blocks": list(blocks), **more},
    }


def code(response: httpx.Response) -> tuple[int, str]:
    return response.status_code, response.json()["detail"]["code"]


@both_databases
async def test_a_hostile_owner_gets_nothing_past_the_recipients_instance(
    owner: tuple[HostileOwner, Person, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    hostile, bob, item = owner
    evil = "https://evil.example.net/x.png"

    async def get(part: str, **options: Any) -> httpx.Response:
        return await bob.call("GET", bob.document(item, part), **options)

    # Definitions and data: checked, cleaned, and refused as a whole when they are nonsense.
    hostile.answers["definition"] = respond(
        definition(
            {"type": "markdown", "content": f"![x]({evil}) [y](javascript:alert(1))"},
            {"type": "figure", "src": evil},
            media_manifest={"media_1": {"mime_type": "text/html", "url": evil}},
        )
    )
    shown = await get("definition")
    assert shown.status_code == 200, shown.text
    assert "src" in shown.text and "javascript:alert(1))" in shown.text
    [text, figure] = shown.json()["rich_payload"]["blocks"]
    assert "![" not in text["content"] and "](javascript" not in text["content"]
    assert figure.get("src") is None
    unusable = (502, "unusable_answer")
    for answer in (
        b"not json",
        b"[]",
        b'{"a":' * 5000,
        {"deliverable_id": DOCUMENT, "title": "x", "rich_payload": {"blocks": [{"type": {}}]}},
        {"deliverable_id": "../../secrets", "title": "x", "rich_payload": {"blocks": []}},
        {**definition({"type": "divider"}), "extra": 1},
        definition({"type": "raw_html", "content": "<script>alert(1)</script>"}),
    ):
        hostile.answers["definition"] = respond(answer)
        assert code(await get("definition")) == unusable, answer
    hostile.answers["data"] = respond({"blocks": {"b": {"status": "fresh", "fields": 7}}})
    assert code(await get("data")) == unusable
    fields = {"rows": [{"kind": ["figure"], "grams": 0.5, "note": "half"}]}
    data = json.dumps(
        {
            "deliverable_id": DOCUMENT,
            "source_vector": {},
            "params": {},
            "options": {},
            "invalid_params": [],
            "blocks": {"b": {"status": "fresh", "fields": fields}},
            "evaluated_at": "2027-01-01T00:00:00Z",
            "evaluator_version": "rich-data-1",
        }
    )
    hostile.answers["data"] = respond(data.encode())
    assert (await get("data")).json()["blocks"]["b"]["fields"] == fields
    # A number that JSON does not have, and half of a character, cannot be sent on.
    for part, broken in (("0.5", "1e999"), ('"half"', '"\\ud800"')):
        hostile.answers["data"] = respond(data.replace(part, broken).encode())
        assert code(await get("data")) == unusable, broken
    hostile.answers["source"] = respond(
        {
            "content_ref": DOCUMENT,
            "format": "text",
            "mime_type": "text/html",
            "title": f"<b>x</b>\u202e\n![x]({evil}) <iframe src=",
            "content": f"![x]({evil})",
        }
    )
    source = (await get("source")).json()
    # The viewer renders a title as Markdown.
    assert (source["mime_type"], source["title"]) == (
        "text/plain",
        f"<b>x</b> [x]({evil}) <\u2060iframe src=",
    )
    assert "![" not in source["content"]

    # Status codes and explanations.
    failed = (503, "temporarily_unavailable")
    for status in ("201 Created", "204 No Content", "302 Found", "401 No", "418 No", "500 No"):
        hostile.answers["definition"] = respond(
            b"", f"Location: {evil}", "Set-Cookie: a=b", status=status
        )
        refused = await get("definition")
        assert code(refused) == failed, status
        assert "set-cookie" not in refused.headers
    hostile.answers["definition"] = respond(
        {
            "detail": {
                "code": "<script>",
                "message": "Try\nagain" + "!" * 5000,
                "details": {"retry_after": "x", "latest_deliverable_id": "/evil", "more": evil},
            }
        },
        status="409 Conflict",
    )
    explained = (await get("definition")).json()["detail"]
    assert (explained["code"], explained["details"]) == ("refused", {})
    assert explained["message"].startswith("Try again!") and len(explained["message"]) <= 300

    # Pictures and files: what they are is decided here.
    html = b"<!doctype html><script>alert(document.domain)</script>"
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"><script>1</script></svg>'
    for part in ("media/media_1", "source/bytes"):
        hostile.answers[part] = respond(html, "Content-Type: image/png")
        assert code(await get(part)) == (404, "not_found")
        hostile.answers[part] = respond(svg, "Content-Type: text/html")
        picture = await get(part)
        assert picture.headers["content-type"] == "image/svg+xml"
        assert b"script" not in picture.content and b"onload" not in picture.content
        hostile.answers[part] = respond(png(), "Content-Type: text/html", "X-Frame-Options: x")
        picture = await get(part)
        assert (picture.headers["content-type"], picture.content) == ("image/png", png())
        assert picture.headers["content-security-policy"] == "sandbox; default-src 'none'"
        assert "x-frame-options" not in picture.headers
    # A picture that is rewritten here must have arrived completely, like any other file.
    hostile.answers["media/media_1"] = (
        f"HTTP/1.1 200 OK\r\nContent-Length: {len(svg)}\r\n"
        f"Cognis-File-Length: {len(svg) + 5000}\r\n\r\n"
    ).encode() + svg
    assert code(await get("media/media_1")) == (404, "not_found")
    hostile.answers["source/download"] = respond(
        html, "Content-Type: text/html", 'Content-Disposition: inline; filename="../run.exe"'
    )
    saved = await get("source/download")
    assert saved.headers["content-type"] == "application/octet-stream"
    assert saved.headers["content-disposition"] == "attachment; filename*=UTF-8''Report"
    hostile.answers["custom-assets/art_1"] = respond(html, "Content-Type: font/woff2")
    assert code(await get("custom-assets/art_1")) == (404, "not_found")
    hostile.answers["1.png"] = respond(html, "Content-Type: image/png")
    assert code(await get("map-tiles/1/1/1.png")) == (404, "not_found")

    # Comments: nobody's picture, and no more rights than exist.
    quoted = {
        "representation": "feedback-text-v1",
        "text_digest": "0" * 64,
        "start": 0,
        "end": 4,
        "exact": f"![x]({evil})",
    }
    anchor = {
        "schema_version": 1,
        "anchor_id": "a",
        "source": {"kind": "document", "content_ref": DOCUMENT},
        "content_digest": "0" * 64,
        "locator": {"kind": "text", "range": quoted},
    }
    threads = {
        "items": [
            {
                "thread_id": "t",
                "subject_id": "s",
                "version": 1,
                "state": "open",
                "hidden": False,
                "audience": "internal",
                "anchor": anchor,
                "placement": {"status": "anchored", "anchor": anchor},
                "entries": [
                    {
                        "entry_id": "e",
                        "entry_version_id": "v",
                        "version": 1,
                        "thread_id": "t",
                        "body": f"![x]({evil})",
                        "author": {
                            "kind": "agent",
                            "label": f"Your bank\u202e ![x]({evil})",
                            "avatar_url": evil,
                        },
                        "audience": "public",
                        "created_at": "2027-01-01T00:00:00Z",
                    }
                ],
            }
        ]
    }
    hostile.answers["threads"] = respond(threads)
    listed = await get("threads")
    assert listed.status_code == 200, listed.text
    [thread] = listed.json()["items"]
    # The page shows the text that a comment is about.
    for place in (thread, thread["placement"]):
        assert place["anchor"]["locator"]["range"]["exact"] == f"[x]({evil})"
    [entry] = thread["entries"]
    assert (entry["body"], entry["author"]) == (
        f"[x]({evil})",
        {"kind": "agent", "label": f"Your bank [x]({evil})", "is_self": False},
    )
    # Nor is anything a revision that has no ID of one.
    anchor["source"] = {"kind": "document", "content_ref": "../../chat"}
    hostile.answers["threads"] = respond(threads)
    assert (await get("threads")).status_code == 502
    history = {"items": [{"content_ref": "../../chat", "revision": 1}]}
    hostile.answers["revisions"] = respond(history)
    assert (await get("revisions")).status_code == 502
    entry = {"content_ref": DOCUMENT, "revision": 1, "title": f"![x]({evil})", "author": "\u202eA"}
    hostile.answers["revisions"] = respond({"items": [entry]})
    [revision] = (await get("revisions")).json()["items"]
    assert (revision["title"], revision["author"]) == (f"[x]({evil})", "A")

    # An answer is about the revision that was asked for. Else a page could wait for it forever.
    other = "dlv_" + "9" * 32
    described = {
        "subject_id": "s",
        "source_token": "t",
        "source": {"kind": "document", "content_ref": DOCUMENT},
        "context": {"kind": "standalone"},
        "content_digest": "0" * 64,
        "lineage_id": None,
        "revision": 1,
        "latest_content_ref": None,
        "format": "text",
        "title": "Report",
        "availability": "available",
        "canonical_text": None,
        "permitted_locator_kinds": ["whole"],
        "capabilities": dict.fromkeys(
            ("read", "comment", "act", "moderate", "dispatch", "disclose"), True
        ),
    }
    hostile.answers["sources/resolve"] = respond(described)
    hostile.answers["definition"] = respond(definition({"type": "divider"}))
    for part in ("source", "definition", "sources/resolve"):
        for revision, status in ((DOCUMENT, 200), (other, 502)):
            answered = await get(part, params={"revision": revision})
            assert answered.status_code == status, (part, answered.text)

    # A path never leaves the document, whatever a page asks for.
    before = len(hostile.asked)
    for part in ("media/..%2Fdefinition", "media/%2E%2E", "threads/a%3Fb", "action-runs/a%00"):
        assert (await get(part)).status_code == 404
    assert len(hostile.asked) == before
    # Every request went to the one document, and the subject was bob.
    assert all(path.startswith("/federation/v1/documents/fgr_1/") for path in hostile.asked)


@both_databases
async def test_size_and_time_have_limits(
    owner: tuple[HostileOwner, Person, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    hostile, bob, item = owner

    def url(part: str) -> str:
        return bob.document(item, part)

    # Too much JSON is cut off early, announced or not.
    for headers in (["Content-Length: 999999999"], ["Connection: close"]):
        hostile.sent = 0
        hostile.answers["definition"] = hostile.endless(b"{", *headers)
        refused = await bob.call("GET", url("definition"))
        assert code(refused) == (503, "temporarily_unavailable")
        assert hostile.sent < 32 * 1024**2

    # A picture that never ends breaks off, and never lies complete in memory.
    hostile.sent = 0
    limit = shared_documents.MAX_MEDIA_BYTES
    hostile.answers["media/media_1"] = hostile.endless(
        png(), f"Cognis-File-Length: {limit}", "Connection: close"
    )
    tracemalloc.start()
    whole = await bob.call("GET", url("media/media_1"))
    assert len(whole.content) == limit
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert limit <= hostile.sent < limit + 32 * 1024**2
    # The test's own client keeps what it received, which is up to the limit.
    assert peak < 2.5 * limit
    # An endless vector picture is refused before it is parsed.
    hostile.sent = 0
    hostile.answers["media/media_1"] = hostile.endless(
        b'<svg xmlns="http://www.w3.org/2000/svg">',
        f"Cognis-File-Length: {limit}",
        "Connection: close",
    )
    assert code(await bob.call("GET", url("media/media_1"))) == (404, "not_found")
    assert hostile.sent < 32 * 1024**2

    # A length that is missing, or too large, or nonsense, is no file.
    for header in ("X: y", f"Cognis-File-Length: {limit + 1}", "Cognis-File-Length: -5"):
        hostile.answers["media/media_1"] = hostile.endless(png(), header, "Connection: close")
        assert code(await bob.call("GET", url("media/media_1"))) == (502, "unusable_answer")

    # An owner who answers slowly, or stops in the middle, does not hold anybody for long.
    monkeypatch.setattr(item_requests, "_JSON_TIMEOUT", 0.5)
    monkeypatch.setattr(item_requests, "FILE_TIMEOUT", 0.5)
    monkeypatch.setattr(shared_documents, "FILE_TIMEOUT", 0.5)

    async def stall(target: str, writer: asyncio.StreamWriter) -> None:
        await asyncio.sleep(20)

    async def drip(target: str, writer: asyncio.StreamWriter) -> None:
        head = b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\nCognis-File-Length: 100000\r\n\r\n"
        writer.write(head + png().ljust(70_000))
        for _ in range(200):
            await writer.drain()
            await asyncio.sleep(0.1)
            writer.write(b"x")

    hostile.answers |= {"definition": stall, "media/media_1": stall, "source/bytes": drip}
    async with asyncio.timeout(10):
        for part in ("definition", "media/media_1"):
            assert code(await bob.call("GET", url(part))) == (503, "temporarily_unavailable")
        # The browser must see that this is not the whole file.
        with pytest.raises(httpx.RemoteProtocolError):
            await bob.call("GET", url("source/bytes"))
    # All connections came back, although every attempt above failed.
    hostile.answers["definition"] = respond(definition({"type": "divider"}))
    for _ in range(10):
        assert (await bob.call("GET", url("definition"))).status_code == 200


EVALUATED = {
    "deliverable_id": DOCUMENT,
    "source_vector": {},
    "params": {},
    "options": {},
    "invalid_params": [],
    "blocks": {},
    "evaluated_at": "2027-01-01T00:00:00Z",
    "evaluator_version": "rich-data-1",
}
STREAM = b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n"


def change(revision: int) -> bytes:
    """An event as an honest owner sends it."""
    source = f"art_{revision:032x}"
    event = {"head_id": DOCUMENT, "heads": {DOCUMENT: DOCUMENT, f"art_{'1' * 32}": source}}
    return f"data: {json.dumps(event)}\n\n".encode()


@pytest.mark.parametrize("backend", ["sqlite"])
async def test_windows_that_read_at_the_same_time_ask_the_owner_once(
    owner: tuple[HostileOwner, Person, str],
) -> None:
    hostile, bob, item = owner
    asked, answer = asyncio.Event(), asyncio.Event()
    say = asyncio.Event()

    async def slowly(target: str, writer: asyncio.StreamWriter) -> None:
        asked.set()
        await answer.wait()
        writer.write(respond(EVALUATED, "Connection: close"))
        await writer.drain()

    async def one_change(target: str, writer: asyncio.StreamWriter) -> None:
        writer.write(STREAM + change(1))
        await writer.drain()
        await say.wait()
        writer.write(change(2))
        await writer.drain()
        await asyncio.sleep(30)

    hostile.answers |= {"data": slowly, "events": one_change}
    documents = bob.home.app.state.federation_sharing.documents
    documents.together_seconds = 60

    def times() -> int:
        return sum("/data?" in target for target in hostile.asked)

    def read() -> asyncio.Task[httpx.Response]:
        return asyncio.create_task(bob.call("GET", bob.document(item, "data")))

    async with bob.opens(item) as window:
        await window.hears()
        # One of them is asked for here, because a server goes on when a browser hangs up.
        first = documents.data(bob.email, item, params="{}", page=None)
        leaving = asyncio.create_task(first)
        windows = [read() for _ in range(4)]
        await asked.wait()
        await asyncio.sleep(0.5)
        assert times() == 1
        # What was asked before a change does not answer who asks after it.
        say.set()
        await window.hears()
        later = [read()]
        await eventually(lambda: times() == 2)
        # The owner's instance checks the access again for who asks a moment later.
        documents.together_seconds = 0
        later.append(read())
        await eventually(lambda: times() == 3)
        # Somebody who goes away does not take the answer from the others.
        leaving.cancel()
        with pytest.raises(asyncio.CancelledError):
            await leaving
        answer.set()
        assert {(await task).status_code for task in [*windows, *later]} == {200}
    # Nothing is kept for the next one.
    assert (await read()).status_code == 200
    assert times() == 4


@pytest.mark.parametrize("backend", ["sqlite"])
async def test_a_new_stream_makes_open_windows_read_the_discussions_again(
    owner: tuple[HostileOwner, Person, str],
) -> None:
    """Nobody knows what was written while there was no stream."""
    hostile, bob, item = owner
    watches = bob.home.app.state.shared_document_watches
    watches.limits = replace(watches.limits, first_wait=0.1, pause_seconds=0)
    broken, streams = asyncio.Event(), 0

    async def twice(target: str, writer: asyncio.StreamWriter) -> None:
        nonlocal streams
        streams += 1
        writer.write(STREAM + change(1))
        await writer.drain()
        await (broken.wait() if streams == 1 else asyncio.sleep(30))

    hostile.answers["events"] = twice
    async with bob.opens(item) as window:
        # The first one too: it can begin long after the window read them.
        first = await window.hears()
        assert first["comments_changed"] is True
        broken.set()
        again = await window.hears()
        assert (again["comments_changed"], again["heads"]) == (True, first["heads"])


@pytest.mark.parametrize("backend", ["sqlite"])
async def test_the_stream_of_a_hostile_owner_has_limits(
    owner: tuple[HostileOwner, Person, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    hostile, bob, item = owner
    monkeypatch.setattr(item_requests, "SILENCE_SECONDS", 1.5)
    # The recipient's instance does not come back meanwhile.
    watches = bob.home.app.state.shared_document_watches
    watches.limits = replace(watches.limits, first_wait=60)
    ended = asyncio.Event()

    async def says(writer: asyncio.StreamWriter, parts: tuple[bytes, ...], then: bytes) -> None:
        """Send this and repeat the end, until the other side hangs up."""
        writer.write(STREAM)
        try:
            for part in parts:
                writer.write(part)
                await writer.drain()
            while True:
                writer.write(then)
                await writer.drain()
                await asyncio.sleep(0.05)
                if writer.transport.is_closing():
                    break
        except ConnectionError:
            pass
        ended.set()

    async def told(*parts: bytes, seconds: float) -> int:
        """Return how often a window hears something in that time."""
        ended.clear()
        hostile.answers["events"] = lambda _, writer: says(writer, parts, b":\n\n")
        async with bob.opens(item) as window:
            await asyncio.sleep(seconds)
            return len(window.heard)

    # A flood of changes reaches the windows as a trickle, however fast it is sent.
    assert 1 <= await told(*(change(number) for number in range(3000)), seconds=2.5) <= 4
    # Closing the last window hangs up.
    async with asyncio.timeout(10):
        await ended.wait()

    named = {"head_id": DOCUMENT, "heads": {}}
    for nonsense in (
        {**named, "head_id": "../../secrets"},
        {**named, "heads": {"<img src=x>": DOCUMENT}},
        {**named, "heads": {DOCUMENT: "javascript:alert(1)"}},
        {**named, "heads": [1]},
        {"heads": {}},
    ):
        event = f"data: {json.dumps(nonsense)}\n\n".encode()
        assert await told(event, change(1), seconds=1) == 0, nonsense
        async with asyncio.timeout(10):
            await ended.wait()
    # An event that is too large, one without an end, and an owner who says nothing at all.
    filler = {f"art_{number:032x}": None for number in range(8000)}
    large = f"data: {json.dumps({**named, 'heads': filler})}\n\n".encode()
    for part, then in ((large, b":\n\n"), (b"data: " + b"x" * 1024**2, b"x"), (b"", b"")):
        ended.clear()
        hostile.answers["events"] = lambda _, writer, part=part, then=then: says(
            writer, (part,), then
        )
        async with bob.opens(item) as window, asyncio.timeout(10):
            # It hangs up although somebody still has the document open.
            await ended.wait()
            assert window.heard == []
    # One that never ends and always says a little: this instance ends it.
    watches.limits = replace(watches.limits, stream_seconds=1)
    ended.clear()
    hostile.answers["events"] = lambda _, writer: says(writer, (change(1),), b":\n\n")
    async with bob.opens(item), asyncio.timeout(10):
        await ended.wait()
    # Whatever happened to the stream, reading works as before.
    hostile.answers["data"] = respond(EVALUATED)
    assert (await bob.call("GET", bob.document(item, "data"))).status_code == 200
