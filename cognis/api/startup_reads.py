"""One request for the reads a cold dashboard start sends at once.

Each requested path runs in process through the whole application, with the
caller's own credentials, exactly as if the browser had sent the GET itself:
the same authentication, rate limit, route and access checks. An item the
caller may not read carries only that route's status, never a body.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import zlib
from collections.abc import AsyncGenerator
from typing import Annotated, Any
from urllib.parse import unquote, urlsplit

from pydantic import BaseModel, Field, StringConstraints
from starlette.requests import Request
from starlette.types import Message

logger = logging.getLogger(__name__)

# Read routes a restored dashboard and its windows load first. The client keeps the same list
# (ui/src/lib/api/startup-reads.ts); a contract test pins them equal.
STARTUP_READ_PREFIXES: tuple[str, ...] = (
    "agents",
    "artifacts/upload/limits",
    "chat/v2/conversations",
    "conversations",
    "dashboard",
    "deliverables",
    "feedback/conversations",
    "inbox",
    "library/items",
    "notifications",
    "package-configurations",
    "projects",
    "provider-monitor",
    "schedules",
    "sessions",
    "tasks",
    "user-preferences",
    "work-items",
)
STARTUP_READ_MAX_ITEMS = 64
STARTUP_READ_MAX_PATH = 1024
# Larger items are left to their own request.
STARTUP_READ_MAX_BODY_BYTES = 2 * 1024 * 1024
# A slow item must not hold back the others; the client reads it again on its own.
STARTUP_READ_ITEM_TIMEOUT_S = 5.0
# Reads running or finished but not yet sent; bounds buffered bodies to _WINDOW * max body.
_WINDOW = 8
_PATH = re.compile(
    r"/api/v1/(?:"
    + "|".join(re.escape(prefix) for prefix in STARTUP_READ_PREFIXES)
    + r")(?:/[^?#]*)?"
)
_FORWARDED_HEADERS = frozenset(
    {
        b"authorization",
        b"cookie",
        b"host",
        b"if-modified-since",
        b"if-none-match",
        b"user-agent",
        b"x-api-key",
        b"x-forwarded-for",
        b"x-forwarded-proto",
        b"x-real-ip",
    }
)


class StartupReadsRequest(BaseModel):
    """Exact same-origin GET paths, with their query strings."""

    paths: list[Annotated[str, StringConstraints(max_length=STARTUP_READ_MAX_PATH)]] = Field(
        max_length=STARTUP_READ_MAX_ITEMS
    )


class StartupReadItem(BaseModel):
    """One path's outcome. ``body`` is present only for a 200 JSON answer."""

    path: str
    status: int
    body: Any | None = None
    headers: dict[str, str] | None = None


def startup_read_allowed(path: str) -> bool:
    """True for an exact allowlisted read path without traversal or fragments."""
    if len(path) > STARTUP_READ_MAX_PATH or "#" in path or not path.isascii():
        return False
    parts = urlsplit(path)
    if parts.scheme or parts.netloc:
        return False
    decoded = unquote(parts.path)
    if (
        decoded != parts.path
        or "/../" in f"{decoded}/"
        or "/./" in f"{decoded}/"
        or "//" in decoded
    ):
        return False
    return _PATH.fullmatch(decoded) is not None


def _kept_header(name: bytes) -> bool:
    # Validators and the routes' own capability headers; never cookies or transport headers.
    return name == b"etag" or name.startswith(b"x-")


_Result = tuple[int, bytes | None, dict[str, str]]


async def _read(request: Request, path: str) -> _Result:
    parts = urlsplit(path)
    scope: dict[str, Any] = {
        "type": "http",
        "asgi": request.scope.get("asgi", {"version": "3.0"}),
        "http_version": request.scope.get("http_version", "1.1"),
        "method": "GET",
        "scheme": request.scope.get("scheme", "http"),
        "server": request.scope.get("server"),
        "client": request.scope.get("client"),
        "root_path": request.scope.get("root_path", ""),
        "path": parts.path,
        "raw_path": parts.path.encode("ascii"),
        "query_string": parts.query.encode("ascii"),
        "headers": [
            (name, value) for name, value in request.scope["headers"] if name in _FORWARDED_HEADERS
        ],
        # Fresh: the middleware authenticates each item from the forwarded credentials.
        "state": {},
        "extensions": {},
    }
    done = asyncio.Event()
    request_sent = False

    async def receive() -> Message:
        nonlocal request_sent
        if not request_sent:
            request_sent = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await done.wait()
        return {"type": "http.disconnect"}

    status = 0
    headers: dict[str, str] = {}
    json_body = False
    chunks: list[bytes] = []
    size = 0

    async def send(message: Message) -> None:
        nonlocal status, json_body, size
        if message["type"] == "http.response.start":
            status = int(message["status"])
            raw_headers = [(name.lower(), value) for name, value in message.get("headers") or []]
            headers.update(
                (name.decode("latin-1"), value.decode("latin-1"))
                for name, value in raw_headers
                if _kept_header(name)
            )
            content_type = dict(raw_headers).get(b"content-type", b"")
            json_body = content_type.split(b";")[0].strip() == b"application/json"
            return
        if message["type"] == "http.response.body" and json_body and status == 200:
            body = message.get("body", b"")
            size += len(body)
            if size > STARTUP_READ_MAX_BODY_BYTES:
                json_body = False
                chunks.clear()
            else:
                chunks.append(body)

    try:
        await request.app(scope, receive, send)
    finally:
        done.set()
    if status == 200 and not json_body:
        # Not a JSON answer that fits: the client sends this read itself.
        return 406, None, {}
    if status != 200:
        return status, None, {}
    return status, b"".join(chunks), headers


async def stream_startup_reads(request: Request, paths: list[str]) -> AsyncGenerator[bytes, None]:
    """Yield one encoded ``StartupReadItem`` line per path, in completion order.

    A slow item never holds back the others: each line goes out as soon as its read ends. At most
    ``_WINDOW`` reads run or wait to be sent, so a slow client holds back new reads, not memory.
    """

    async def one(path: str) -> _Result:
        if not startup_read_allowed(path):
            return 400, None, {}
        try:
            return await asyncio.wait_for(_read(request, path), STARTUP_READ_ITEM_TIMEOUT_S)
        except TimeoutError:
            return 504, None, {}
        except Exception:
            # The route already answered 500 (ServerErrorMiddleware); keep the other items.
            logger.exception("startup read failed", extra={"path": urlsplit(path).path})
            return 500, None, {}

    async def encoded(path: str) -> bytes:
        status, body, headers = await one(path)
        item = b'{"path":' + json.dumps(path).encode() + b',"status":' + str(status).encode()
        if body is not None:
            item += b',"body":' + body + b',"headers":' + json.dumps(headers).encode()
        return item + b"}\n"

    waiting = iter(paths)
    running: set[asyncio.Task[bytes]] = set()
    try:
        while True:
            for path in waiting:
                running.add(asyncio.ensure_future(encoded(path)))
                if len(running) >= _WINDOW:
                    break
            if not running:
                return
            done, running = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                yield task.result()
    finally:
        for task in running:
            task.cancel()
        await asyncio.gather(*running, return_exceptions=True)


async def gzip_lines(lines: AsyncGenerator[bytes, None]) -> AsyncGenerator[bytes, None]:
    """Gzip a line stream, flushing after every line so each one arrives when it is ready."""
    compressor = zlib.compressobj(6, zlib.DEFLATED, 31)
    try:
        async for line in lines:
            yield compressor.compress(line) + compressor.flush(zlib.Z_SYNC_FLUSH)
        yield compressor.flush()
    finally:
        await lines.aclose()
