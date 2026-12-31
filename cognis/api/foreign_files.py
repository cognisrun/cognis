"""Files of other instances, passed on to people here (docs/specs/08-federation.md, 10.2)."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from typing import Any
from urllib.parse import quote

from starlette.responses import Response, StreamingResponse
from starlette.types import Receive, Scope, Send

from cognis.artifacts.ranges import parse_byte_range
from cognis.artifacts.store import sanitize_artifact_filename
from cognis.core.federation.item_requests import ForeignFile
from cognis.core.federation.transport import FederationUnreachableError

# Nothing from another instance may be kept, act, or be taken for something else, also when
# somebody opens its address directly.
FOREIGN_HEADERS = {
    "Cache-Control": "private, no-store",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "sandbox; default-src 'none'",
    "Cross-Origin-Resource-Policy": "same-origin",
}
FILE_RESPONSES: dict[int | str, dict[str, Any]] = {
    200: {"content": {"application/octet-stream": {}}, "description": "The file"}
}


class ForeignFileResponse(StreamingResponse):
    """Passes a file on without holding more than a part of it.

    The announced length makes the server cut the connection when a file breaks off, so that
    the browser does not take the first part for the whole.
    """

    def __init__(
        self, file: ForeignFile, *, inline: bool = False, part: tuple[int, int] | None = None
    ) -> None:
        """``inline`` is for pictures, PDFs and sound, whose type was checked.

        ``part`` is the first and the last byte that the browser asked for.
        """
        self._file = file
        first, last = part or (0, file.length - 1)
        disposition = "inline" if inline else "attachment"
        # Its owner chose the name. Two dots in a row are no path here, but refused as one.
        name = re.sub(r"\.{2,}", ".", file.filename)
        filename = quote(sanitize_artifact_filename(name))
        super().__init__(
            _until_it_breaks_off(file, first, last),
            status_code=200 if part is None else 206,
            media_type=file.mime_type,
            headers={
                **FOREIGN_HEADERS,
                "Content-Disposition": f"{disposition}; filename*=UTF-8''{filename}",
                "Content-Length": str(last - first + 1),
                **(
                    {} if part is None else {"Content-Range": f"bytes {first}-{last}/{file.length}"}
                ),
            },
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            await self._file.aclose()


async def playable(file: ForeignFile, wanted: str | None) -> Response:
    """Return a recording, or the part of it that a ``Range`` header names.

    Safari plays nothing that it cannot ask for in parts. What comes before the part is read
    and dropped: a recording is short, and its owner's instance only sends it whole.
    """
    try:
        first, last, partial = parse_byte_range(wanted, file.length)
    except ValueError:
        await file.aclose()
        return Response(
            status_code=416,
            headers={**FOREIGN_HEADERS, "Content-Range": f"bytes */{file.length}"},
        )
    response = ForeignFileResponse(file, inline=True, part=(first, last) if partial else None)
    response.headers["Accept-Ranges"] = "bytes"
    return response


async def _until_it_breaks_off(file: ForeignFile, first: int, last: int) -> AsyncIterator[bytes]:
    position = 0
    try:
        async for part in file.parts():
            if wanted := part[max(first - position, 0) : max(last + 1 - position, 0)]:
                yield wanted
            position += len(part)
            if position > last:
                return
    except FederationUnreachableError:
        return  # Its reason is logged where it happened.
