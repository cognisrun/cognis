"""Telling other instances when a document that one of their people has open changes (spec 10.1).

One stream belongs to one grant. It says which revisions are current and never what is in
them, so the reader asks for the content as before, and that request is authorized again.

Whether the person still has access is asked before every part that is sent. A stream on
which nothing happens asks regularly, and at once when a grant ended, so it closes soon after
the access did. Between two parts it holds no database session. Changes that a slow reader did
not take yet become one, so nothing piles up here.
"""

from __future__ import annotations

import asyncio
import contextlib
import uuid
from collections.abc import AsyncIterator
from typing import Any

from prometheus_client import Gauge

from cognis.core.document_watches import DocumentWatches
from cognis.core.federation.document_api import DocumentChange
from cognis.core.federation.projects import split_reference
from cognis.core.federation.streams import (
    STILL_HERE,
    EndedGrants,
    HeldStream,
    StreamLimits,
    StreamPlaces,
    TooManyStreamsError,
)
from cognis.core.feedback.primitives import Actor, FeedbackError
from cognis.core.feedback.sources import SharedRow, Sources
from cognis.models.rich_data import WatchDocument

OPEN_STREAMS = Gauge(
    "cognis_federation_document_streams",
    "Documents that people on other instances have open and are told about changes",
)

# What an event says about more than revisions, and what a person must be allowed to do for it.
_NEWS = {"action_runs_changed": "act", "comments_changed": "comment"}


class DocumentStream(HeldStream):
    """What one person hears about one document. Close it."""

    def __init__(self, events: DocumentEvents, actor: Actor, instance: str) -> None:
        """Use :meth:`DocumentEvents.open`."""
        super().__init__(actor.identity, instance, events.limits.check_seconds)
        self.key = f"federation_{uuid.uuid4().hex}"
        self.actor = actor
        # The grant, with the document when it is one of a project.
        self.shared_as = actor.federation_grant_id or ""
        self._events = events
        self._news = asyncio.Event()
        self._change: dict[str, Any] | None = None
        # What was said last, and what the person might do then.
        self._last: DocumentChange | None = None
        self._may: frozenset[str] = frozenset(_NEWS.values())
        # News to say. What they may not hear stays here, for the case that they may later.
        self._unheard: set[str] = set()
        # What a person must be allowed to do to hear the part that is handed over now.
        self._needs: frozenset[str] = frozenset()

    async def tell(self, change: dict[str, Any]) -> None:
        """Take a change from the document watch. Never waits for the reader.

        News that the person could not hear a moment ago wakes nobody: else each comment
        would cost a question for every reader who may not even read it.
        """
        self._unheard |= {name for name in _NEWS if change.get(name)}
        if (
            self._change is None
            and not change.get("unavailable")
            and DocumentChange(head_id=change["head_id"], heads=change["heads"]) == self._last
            and not any(_NEWS[name] in self._may for name in self._unheard)
        ):
            return
        self._change = change
        self._news.set()

    def end(self) -> None:
        """Send nothing more, not even what is waiting."""
        super().end()
        self._news.set()

    async def allowed(self) -> bool:
        """Whether the person still has the document, and may hear this part of the news."""
        capabilities = await self._events.capabilities(self.actor)
        return capabilities is not None and self._needs <= capabilities

    async def parts(self) -> AsyncIterator[bytes]:
        """Yield the stream as server-sent events, until its time or the access is over."""
        limits = self._events.limits
        loop = asyncio.get_running_loop()
        ends = loop.time() + limits.seconds
        due = loop.time() + limits.check_seconds
        while (now := loop.time()) < ends:
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(max(min(ends, due) - now, 0)):
                    await self._news.wait()
            self._news.clear()
            change, self._change = self._change, None
            if self.ended.is_set() or (change is not None and change.get("unavailable")):
                return
            capabilities = await self._events.capabilities(self.actor)
            if capabilities is None or self.ended.is_set():
                return
            self._may = capabilities
            told = self._last
            if change is not None:
                told = DocumentChange(head_id=change["head_id"], heads=change["heads"])
            # Without the permission, not even the moment of a run or comment may show.
            news = {name for name in self._unheard if _NEWS[name] in capabilities}
            if told is not None and (news or told != self._last):
                self._unheard -= news
                self._last = told
                told = told.model_copy(update=dict.fromkeys(news, True))
                self._needs = frozenset(_NEWS[name] for name in news)
                yield f"data: {told.model_dump_json()}\n\n".encode()
                self._needs = frozenset()
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(limits.pause_seconds):
                        await self.ended.wait()
                due = loop.time() + limits.check_seconds
                continue
            if loop.time() >= due:
                yield STILL_HERE
                due = loop.time() + limits.check_seconds

    def close(self) -> None:
        """Forget the stream and stop watching the document."""
        self._events.forget(self)


class DocumentEvents:
    """The streams that this replica holds open for people on other instances."""

    def __init__(
        self, sources: Sources, watches: DocumentWatches, limits: StreamLimits | None = None
    ) -> None:
        """``sources`` answers who has access; ``watches`` notices changes, as for people here."""
        self.limits = limits or StreamLimits()
        self._places: StreamPlaces[DocumentStream] = StreamPlaces(OPEN_STREAMS)
        self._sources = sources
        self._watches = watches
        # A document of a project is shared by the grant for the project.
        self._ended = EndedGrants(
            sources.factory,
            lambda: [
                (split_reference(stream.shared_as)[0], stream) for stream in self._places.held
            ],
        )

    async def open(self, actor: Actor, instance: str, head_ref: str) -> DocumentStream:
        """Start to watch a document that ``actor`` may read now, at the revision ``head_ref``.

        The first thing the stream says is what is current, so nothing is missed between two
        streams. A new stream for a grant ends the one before, whose reader may be gone. One
        that is ended while it starts is not counted any more, though its single database read
        may still run. Raises :class:`FeedbackError` when there are too many.
        """
        for other in list(self._places.held):
            if other.shared_as == actor.federation_grant_id:
                other.end()
                self.forget(other)
        stream = DocumentStream(self, actor, instance)
        try:
            self._places.take(stream, self.limits)
        except TooManyStreamsError as exc:
            raise _too_many() from exc

        async def resolve() -> SharedRow | None:
            try:
                async with self._sources.factory() as session:
                    return await self._sources.shared_document(session, actor)
            except FeedbackError:
                return None

        try:
            await self._watches.watch(
                stream.key,
                WatchDocument(view_id=stream.key, deliverable_id=head_ref, mode="follow"),
                resolve,
                stream.tell,
                comments=True,
                # Before each part, and for many comments at once.
                send_checks_access=True,
            )
        except ValueError as exc:
            # This replica has no room for another view of anybody.
            self.forget(stream)
            raise _too_many() from exc
        except BaseException:
            self.forget(stream)
            raise
        return stream

    async def capabilities(self, actor: Actor) -> frozenset[str] | None:
        """Return what the person may do with the document now, or None without access."""
        async with self._sources.factory() as session:
            access = await self._sources.federated_access(session, actor)
        return None if access is None else access.capabilities

    def forget(self, stream: DocumentStream) -> None:
        """Give the place of a stream back."""
        if self._places.give_back(stream):
            self._watches.unwatch(stream.key)

    def wake(self) -> None:
        """Look for grants that ended. Called when something for other instances was committed."""
        self._ended.wake()

    async def close(self) -> None:
        """End every stream and take no new ones, because this replica stops."""
        self._places.close()
        await self._ended.close()


def _too_many() -> FeedbackError:
    return FeedbackError(429, "too_many_streams", "Too many documents are open")
