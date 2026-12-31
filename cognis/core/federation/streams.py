"""Streams that stay open between instances: how many, how they end, and how they are read.

What such a stream says is the business of its feature. The rules are the same for all of
them (spec section 10): whether the person still has access is asked before every part, at
least every ``check_seconds``, and again while a part waits for a slow connection.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass
from time import monotonic
from typing import Final

from prometheus_client import Gauge
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.federation.transport import FederationStream
from cognis.logging import get_logger
from cognis.store.federation_models import FederationGrantRow

logger = get_logger(__name__)

# How long the other side may hear nothing. A comment line fills the time. Whoever hears
# nothing for ``SILENCE_SECONDS`` may take the other side for gone.
CHECK_SECONDS: Final = 15.0
SILENCE_SECONDS: Final = 3 * CHECK_SECONDS
# Ignored by the other side. It keeps proxies from ending the connection.
STILL_HERE: Final = b":\n\n"
# Agents that are no Cognis end their lines either way. It begins with the one letter that both
# have, which is many times as fast to find.
_END_OF_EVENT: Final = re.compile(rb"\n\r?\n")
# All of it but its last byte can be in the parts before the one that ends an event.
_LONGEST_END: Final = 3
# JSON of an event is one line, or some thousand when an agent makes it easy to read.
_MAX_LINES: Final = 10_000
# 2,000 events in a second. An empty one takes two bytes and as long as any other, and a thousand of
# them come in one part, for which the transport counts a single step.
_EVENTS_AT_ONCE: Final = 200
_EVENTS_AT_ONCE_SECONDS: Final = 0.1


@dataclass(frozen=True, slots=True)
class StreamLimits:
    """What open streams of one feature may take of one replica."""

    per_person: int = 32
    per_instance: int = 256
    altogether: int = 1024
    # The other side opens the next one when it still needs it.
    seconds: float = 3600.0
    check_seconds: float = CHECK_SECONDS
    # After a part, what happens next becomes one for this long.
    pause_seconds: float = 3.0


class AccessEndedError(Exception):
    """The access ended before something reached the connection."""


class TooManyStreamsError(Exception):
    """There is no place for another stream."""


class EventTooLargeError(Exception):
    """The other side says more at once than it may."""


class HeldStream:
    """One open stream to one person."""

    def __init__(self, person: str, instance: str, check_seconds: float) -> None:
        """``person`` and ``instance`` are what the limits count."""
        self.person = person
        self.instance = instance
        self.ended = asyncio.Event()
        self._check_seconds = check_seconds

    def end(self) -> None:
        """Send nothing more, not even what is waiting."""
        self.ended.set()

    async def allowed(self) -> bool:
        """Whether the person may hear the part that is handed over now."""
        raise NotImplementedError

    async def hand_over(self, send: Callable[[], Awaitable[None]]) -> None:
        """Wait until the connection took a part, and take it back when the access ends first.

        The access was checked before the part was made, and a slow connection may take it
        only much later. Raises :class:`AccessEndedError` when it was not sent.
        """

        async def while_open() -> None:
            if self.ended.is_set():
                raise AccessEndedError
            await send()

        sent = asyncio.create_task(while_open())
        ended = asyncio.create_task(self.ended.wait())
        try:
            while not sent.done():
                await asyncio.wait(
                    {sent, ended},
                    timeout=self._check_seconds,
                    return_when=asyncio.FIRST_COMPLETED,
                )
                if not sent.done() and (ended.done() or not await self.allowed()):
                    raise AccessEndedError
            await sent
        finally:
            for task in (sent, ended):
                task.cancel()
            await asyncio.gather(sent, ended, return_exceptions=True)


class StreamPlaces[S: HeldStream]:
    """The streams of one feature that this replica holds open."""

    def __init__(self, gauge: Gauge) -> None:
        """``gauge`` shows how many there are."""
        self.held: set[S] = set()
        self._gauge = gauge
        self._closed = False

    def take(self, stream: S, limits: StreamLimits) -> None:
        """Count a stream. Raises :class:`TooManyStreamsError`."""
        if (
            self._closed
            or len(self.held) >= limits.altogether
            or sum(other.instance == stream.instance for other in self.held) >= limits.per_instance
            or sum(other.person == stream.person for other in self.held) >= limits.per_person
        ):
            raise TooManyStreamsError
        self.held.add(stream)
        self._gauge.set(len(self.held))

    def give_back(self, stream: S) -> bool:
        """Stop counting a stream. False if that happened before."""
        if stream not in self.held:
            return False
        self.held.discard(stream)
        self._gauge.set(len(self.held))
        return True

    def close(self) -> None:
        """End every stream and take no new ones, because this replica stops."""
        self._closed = True
        for stream in list(self.held):
            stream.end()


class EndedGrants:
    """Ends streams at once when their grant ended, and not only when they ask for the access."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        streams: Callable[[], list[tuple[str, HeldStream]]],
    ) -> None:
        """``streams`` names every open stream with its grant."""
        self._session_factory = session_factory
        self._streams = streams
        self._look_again = False
        self._looking: asyncio.Task[None] | None = None

    def wake(self) -> None:
        """Look for them. Called when something for other instances was committed."""
        if not self._streams():
            return
        self._look_again = True
        if self._looking is None or self._looking.done():
            self._looking = asyncio.create_task(self._look(), name="federation-ended-grants")

    async def close(self) -> None:
        """Wait for a look that is under way."""
        if self._looking is not None:
            await self._looking

    async def _look(self) -> None:
        # One query for all streams, however many of them there are and changes come.
        try:
            while self._look_again:
                self._look_again = False
                streams = self._streams()
                async with self._session_factory() as session:
                    active = set(
                        await session.scalars(
                            select(FederationGrantRow.grant_id).where(
                                FederationGrantRow.grant_id.in_({grant for grant, _ in streams}),
                                FederationGrantRow.status == "active",
                            )
                        )
                    )
                for grant_id, stream in streams:
                    if grant_id not in active:
                        stream.end()
        except Exception:
            # Every stream asks for itself anyway, only later.
            logger.exception("Could not look for ended grants of open streams")


async def read_events(stream: FederationStream, max_bytes: int) -> AsyncGenerator[bytes, None]:
    """Yield the data of every event of a stream of another instance.

    Comments only say that it is still there. Raises :class:`EventTooLargeError`, and what
    ``stream.read`` raises.
    """
    waiting = bytearray()
    # Nothing before this place is the end of an event.
    looked = 0
    events, since = 0, monotonic()
    while part := await stream.read():
        waiting += part
        begin = 0
        while (end := _END_OF_EVENT.search(waiting, max(begin, looked))) is not None:
            event = bytes(waiting[begin : end.start()]).removesuffix(b"\r")
            if len(event) > max_bytes:
                raise EventTooLargeError
            begin = end.end()
            events += 1
            if events == _EVENTS_AT_ONCE:
                await asyncio.sleep(max(since + _EVENTS_AT_ONCE_SECONDS - monotonic(), 0))
                events, since = 0, monotonic()
            if data := _data_of(event):
                yield b"\n".join(data)
        del waiting[:begin]
        looked = max(len(waiting) - _LONGEST_END + 1, 0)
        # The end can be there but for its last byte.
        if len(waiting) - _LONGEST_END > max_bytes:
            raise EventTooLargeError


def _data_of(event: bytes) -> list[bytes]:
    """Return the lines of its data. An event without any is a comment."""
    # Before the lines are made. It stops at the limit, which is faster than to count them.
    if any(len(event.split(end, _MAX_LINES)) > _MAX_LINES for end in (b"\n", b"\r")):
        raise EventTooLargeError
    lines = event.splitlines()
    if len(lines) > _MAX_LINES:
        raise EventTooLargeError
    return [
        line.removeprefix(b"data:").removeprefix(b" ")
        for line in lines
        if line.startswith(b"data:")
    ]
