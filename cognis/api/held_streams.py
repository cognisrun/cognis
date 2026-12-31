"""Answers that stay open for a person on another instance."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable

from fastapi.responses import StreamingResponse
from starlette.requests import ClientDisconnect
from starlette.types import Message, Receive, Scope, Send

from cognis.core.federation.streams import AccessEndedError, HeldStream


class HeldStreamResponse(StreamingResponse):
    """Tells one reader what happens, for as long as they read what they are told."""

    # Little is sent at a time, so a reader who does not take it for this long is gone.
    PATIENCE = 30.0

    def __init__(
        self, stream: HeldStream, parts: AsyncIterator[bytes], close: Callable[[], None]
    ) -> None:
        """``parts`` are server-sent events. ``close`` is called at the end, whatever happens."""
        self._stream = stream
        self._close = close
        super().__init__(
            parts,
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        """Send the parts, and take back what waits for the connection when access ends."""

        async def patiently(message: Message) -> None:
            # The end of the answer says nothing, and may come after the access.
            is_end = message["type"] == "http.response.body" and not message.get("body")
            async with asyncio.timeout(1.0 if is_end else self.PATIENCE):
                if is_end:
                    await send(message)
                else:
                    await self._stream.hand_over(lambda: send(message))

        try:
            await super().__call__(scope, receive, patiently)
        except (ClientDisconnect, TimeoutError, AccessEndedError):
            pass  # The server closes the connection, because the answer is not complete.
        finally:
            self._close()
