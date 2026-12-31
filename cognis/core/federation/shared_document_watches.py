"""Documents and projects of other instances that people here have open (spec 10.2 and 12).

The counterpart of :class:`cognis.core.document_watches.DocumentWatches`. All views that one
person has of one thing share one event stream from its owner's instance, whichever
replicas they are connected to: the replica that has its lease listens, and tells the others
that something changed. They learn no more than that, and their views read again.

Without a stream nothing is lost for long. A view reads when it opens and after an action,
and the first thing that a new stream says is what is current.
"""

from __future__ import annotations

import asyncio
import contextlib
import random
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, ClassVar, cast, get_args

from pydantic import BaseModel

from cognis.core.cluster_signals import (
    ClusterSignalKind,
    ClusterSignalScope,
    ClusterSignalService,
)
from cognis.core.federation.document_api import DocumentChange
from cognis.core.federation.project_api import ProjectChange, ProjectPart
from cognis.core.feedback.primitives import FeedbackError, digest
from cognis.logging import get_logger
from cognis.store.coordination import DatabaseLeaseStore, Lease

logger = get_logger(__name__)

Tell = Callable[[dict[str, Any]], Awaitable[None]]

# What a replica tells the others: that something changed and what, or that nobody listens any
# more. For a document that is the revision and a name for the state it is in now, and what else
# there is news about. For a project it is the parts, and the chat and task.
_CHANGED, _FREE = "changed", "free"
_MAX_SAID = 160
_NEWS = {"runs": "action_runs_changed", "comments": "comments_changed"}
# Refusals that waiting does not change.
_OVER = frozenset({404, 409, 410})


@dataclass(frozen=True, slots=True)
class WatchLimits:
    """What open documents, or open projects, of other instances may take of one replica."""

    per_connection: int = 32
    per_person: int = 32
    altogether: int = 1024
    lease_seconds: float = 30.0
    # A stream that ends earlier counts as a failure.
    settled_seconds: float = 30.0
    first_wait: float = 2.0
    longest_wait: float = 300.0
    # Between two changes. An honest owner waits longer, so this only slows a flood.
    pause_seconds: float = 1.0
    close_seconds: float = 5.0
    # An honest owner ends a stream after an hour.
    stream_seconds: float = 3900.0


@dataclass(eq=False)
class _Open[C: BaseModel]:
    """One document or project that one person has open, and everybody here who sees it."""

    email: str
    item_id: str
    views: dict[tuple[str, str], Tell] = field(default_factory=dict)
    # What a view that comes later has to know. None while another replica listens, or nobody.
    current: C | None = None
    # Set when it is worth another try.
    retry: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[None] | None = None
    # What another replica heard and the views here did not hear yet. Slow ones miss nothing
    # but the steps in between.
    waiting: C | None = None
    passing: asyncio.Task[None] | None = None


class _SharedWatches[C: BaseModel]:
    """Owns the streams of this replica and who is told what they say."""

    # What the lease of a stream is called.
    LEASE: ClassVar[str]

    def __init__(
        self,
        listen: Callable[[str, str], AsyncGenerator[C, None]],
        may_read: Callable[[str, str], Awaitable[bool]],
        leases: DatabaseLeaseStore,
        cluster: ClusterSignalService,
        *,
        on_change: Callable[[str], None],
        limits: WatchLimits | None = None,
    ) -> None:
        """``listen`` yields what the owner's instance says to one person until it ends the
        stream, and raises ``FeedbackError`` when there is none. ``may_read`` decides here,
        before anything is passed on, whether the person still has access. ``on_change`` hears
        about every change before the views do."""
        self.limits = limits or WatchLimits()
        self._listen = listen
        self._may_read = may_read
        self._leases = leases
        self._cluster = cluster
        self._on_change = on_change
        self._documents: dict[str, _Open[C]] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self._closed = False
        # Set when the shutdown waits no longer. Nothing starts after that.
        self._late = False

    # --- What differs between documents and projects ---

    def _said(self, change: C) -> str:
        """Put a change into the words for other replicas."""
        raise NotImplementedError

    def _heard(self, words: list[str], waiting: C | None) -> C:
        """Read the words of another replica, together with what was not passed on yet."""
        raise NotImplementedError

    def _begins(self, change: C) -> C:
        """Add to the first change of a stream what may have happened before it."""
        return change

    def _remembered(self, change: C) -> C | None:
        """Return what a view that comes later has to know, if anything."""
        raise NotImplementedError

    def _message(
        self, view_id: str, *, change: C | None = None, unavailable: bool = False
    ) -> dict[str, Any]:
        """Say it to a view."""
        raise NotImplementedError

    # --- Views ---

    async def watch(
        self, connection_id: str, view_id: str, email: str, item_id: str, tell: Tell
    ) -> None:
        """Tell a view about changes from now on. Raises ``ValueError`` above a limit."""
        # An item belongs to one person, so whoever passes this is the one of the document.
        if not await self._may_read(email, item_id):
            await tell(self._message(view_id, unavailable=True))
            return
        held = self._documents
        views = [view for document in held.values() for view in document.views]
        if (
            self._closed
            or sum(view[0] == connection_id for view in views) >= self.limits.per_connection
            or (
                item_id not in held
                and (
                    len(held) >= self.limits.altogether
                    or sum(other.email == email for other in held.values())
                    >= self.limits.per_person
                )
            )
        ):
            raise ValueError("document_watch_limit")
        document = held.setdefault(item_id, _Open[C](email, item_id))
        document.views[connection_id, view_id] = tell
        if document.task is None:
            document.task = self._start(self._keep_listening(document))
        elif document.current is not None:
            await tell(self._message(view_id, change=document.current))

    def unwatch(self, connection_id: str, view_id: str | None = None) -> None:
        """Forget views. The stream of a document that nobody sees any more ends."""
        for document in list(self._documents.values()):
            for view in list(document.views):
                if view[0] == connection_id and view_id in (None, view[1]):
                    del document.views[view]
            if not document.views:
                self._stop(document)

    def changed_elsewhere(self, item_id: str, what: str) -> None:
        """Hear from the replica that listens to a document."""
        document = self._documents.get(item_id)
        if document is None:
            return
        if what == _FREE:
            document.retry.set()
            return
        self._on_change(item_id)
        document.waiting = self._heard(what.split(":")[1:], document.waiting)
        if document.passing is None or document.passing.done():
            document.passing = self._start(self._pass_on(document))

    async def _pass_on(self, document: _Open[C]) -> None:
        while (change := document.waiting) is not None:
            document.waiting = None
            # The access can have ended since the other replica checked it.
            if not await self._may_read(document.email, document.item_id):
                await self._tell_all(document, unavailable=True)
                self._stop(document)
                return
            await self._tell_all(document, change=change)

    async def close(self) -> None:
        """Stop listening, because this replica stops. Another one takes over at once."""
        self._closed = True
        for document in list(self._documents.values()):
            self._stop(document)
        if self._tasks:
            # A window that does not take its news must not hold the shutdown up. A lease that
            # is not given back in time expires.
            _, late = await asyncio.wait(self._tasks, timeout=self.limits.close_seconds)
            self._late = True
            for task in late:
                task.cancel()

    def _start(self, work: Any) -> asyncio.Task[None]:
        task = asyncio.create_task(work, name="shared-document-watch")
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def _stop(self, document: _Open[C]) -> None:
        if self._documents.get(document.item_id) is document:
            del self._documents[document.item_id]
        if document.task is not None and document.task is not asyncio.current_task():
            document.task.cancel()

    # --- One document ---

    async def _keep_listening(self, document: _Open[C]) -> None:
        """Listen while somebody here sees the document, or wait while another replica does."""
        failures = 0
        loop = asyncio.get_running_loop()
        while True:
            document.retry.clear()
            started = loop.time()
            try:
                if not await self._listen_once(document):
                    await self._pause(document, self.limits.lease_seconds / 2)
                    continue
                settled = loop.time() - started >= self.limits.settled_seconds
                failures = 0 if settled else failures + 1
            except FeedbackError as exc:
                if exc.status in _OVER:
                    # The views ask why, and show it.
                    self._on_change(document.item_id)
                    await self._tell_all(document, unavailable=True)
                    self._stop(document)
                    return
                failures += 1
            except Exception:
                # The page goes on without news, and reads when it needs something.
                logger.exception("Listening to another instance failed")
                failures += 1
            wait = min(self.limits.first_wait * 2 ** min(failures, 10), self.limits.longest_wait)
            # Everybody who listened to the same instance comes back at another moment.
            await self._pause(document, wait * random.uniform(0.5, 1.0))

    async def _listen_once(self, document: _Open[C]) -> bool:
        """Listen until the stream ends. False when another replica listens already."""
        lease = await self._leases.acquire(
            f"{self.LEASE}:{document.item_id}",
            # The same owner may take its own lease again, when the page is opened again
            # before the last stream is closed.
            self._cluster.controller_id,
            ttl_seconds=self.limits.lease_seconds,
        )
        if lease is None:
            return False
        over = False
        try:
            await self._listen_with(document, lease)
        except FeedbackError as exc:
            over = exc.status in _OVER
            raise
        finally:
            document.current = None
            if not self._late:
                await asyncio.shield(self._start(self._release(document, lease, over=over)))
        return True

    async def _pause(self, document: _Open[C], seconds: float) -> None:
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(seconds):
                await document.retry.wait()

    async def _listen_with(self, document: _Open[C], lease: Lease) -> None:
        """Pass on what the owner says, for as long as this replica has the lease."""
        hearing = asyncio.create_task(self._hear(document))
        keeping = asyncio.create_task(self._renew(document, lease))
        try:
            done, _ = await asyncio.wait(
                {hearing, keeping},
                timeout=self.limits.stream_seconds,
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in done:
                task.result()
        finally:
            for task in (hearing, keeping):
                task.cancel()
            await asyncio.gather(hearing, keeping, return_exceptions=True)

    async def _renew(self, document: _Open[C], lease: Lease) -> None:
        held: Lease | None = lease
        while held is not None:
            await asyncio.sleep(self.limits.lease_seconds / 3)
            if not await self._may_read(document.email, document.item_id):
                raise FeedbackError(410, "no_longer_shared", "This is no longer shared with you.")
            held = await self._leases.renew(held, ttl_seconds=self.limits.lease_seconds)

    async def _hear(self, document: _Open[C]) -> None:
        first = True
        async with contextlib.aclosing(self._listen(document.email, document.item_id)) as said:
            async for change in said:
                # The person can have declined it, or this instance can have blocked the
                # other one, since the stream began.
                if not await self._may_read(document.email, document.item_id):
                    raise FeedbackError(410, "no_longer_shared", "This is no longer shared.")
                if first:
                    change = self._begins(change)
                    first = False
                document.current = self._remembered(change)
                self._on_change(document.item_id)
                await asyncio.gather(
                    self._tell_all(document, change=change),
                    self._announce(document, f"{_CHANGED}:{self._said(change)}"),
                )
                await asyncio.sleep(self.limits.pause_seconds)

    async def _release(self, document: _Open[C], lease: Lease, *, over: bool) -> None:
        try:
            await self._leases.release(lease)
            if over or self._closed or not document.views:
                # Another replica takes over at once, or finds the same.
                await self._announce(document, _FREE)
        except Exception:
            # It expires by itself.
            logger.warning("Could not release what was open of another instance", exc_info=True)

    async def _announce(self, document: _Open[C], what: str) -> None:
        await self._cluster.publish(
            ClusterSignalKind.SHARED_DOCUMENT_CHANGED,
            scope=ClusterSignalScope(incoming_item_id=document.item_id),
            revision=what,
        )

    async def _tell_all(
        self, document: _Open[C], *, change: C | None = None, unavailable: bool = False
    ) -> None:
        # One view that is gone must not keep the others from hearing it.
        await asyncio.gather(
            *(
                tell(self._message(view_id, change=change, unavailable=unavailable))
                for (_, view_id), tell in list(document.views.items())
            ),
            return_exceptions=True,
        )


class SharedDocumentWatches(_SharedWatches[DocumentChange]):
    """The Rich documents of other instances that people here have open."""

    LEASE = "shared-document"

    def _said(self, change: DocumentChange) -> str:
        state = digest(change.model_dump_json(include={"head_id", "heads"}).encode())[:32]
        news = "".join(f":{name}" for name, field in _NEWS.items() if getattr(change, field))
        return f"{change.head_id}:{state}{news}"

    def _heard(self, words: list[str], waiting: DocumentChange | None) -> DocumentChange:
        # This replica does not know the revisions of the sources. The name of their state is
        # enough for a view to see that it has to read again.
        head_id, state, *news = words
        return DocumentChange(
            head_id=head_id,
            heads={"": state},
            **{
                field: name in news or (waiting is not None and getattr(waiting, field))
                for name, field in _NEWS.items()
            },
        )

    def _begins(self, change: DocumentChange) -> DocumentChange:
        # What is current it says itself. What was commented before it began, and after a window
        # here read the discussions, nobody knows.
        return change.model_copy(update={"comments_changed": True})

    def _remembered(self, change: DocumentChange) -> DocumentChange:
        return change.model_copy(update=dict.fromkeys(_NEWS.values(), False))

    def _message(
        self, view_id: str, *, change: DocumentChange | None = None, unavailable: bool = False
    ) -> dict[str, Any]:
        # Like ``DocumentWatches``, so that one viewer understands both.
        news = {"head_id": None, "heads": {}} if change is None else change.model_dump()
        return {
            "type": "document_changed",
            "view_id": view_id,
            "lineage_id": "",
            **news,
            "unavailable": unavailable,
        }


class SharedProjectWatches(_SharedWatches[ProjectChange]):
    """The projects of other instances that people here have open."""

    LEASE = "shared-project"

    def _said(self, change: ProjectChange) -> str:
        parts = "+".join(change.parts)
        words = f"{parts}:{change.chat_id or ''}:{change.task_id or ''}"
        # Without the IDs a view reads more than it has to, and misses nothing.
        return words if len(f"{_CHANGED}:{words}") <= _MAX_SAID else f"{parts}::"

    def _heard(self, words: list[str], waiting: ProjectChange | None) -> ProjectChange:
        said, chat_id, task_id = words
        known = get_args(ProjectPart)
        change = ProjectChange(
            parts=[cast(ProjectPart, part) for part in said.split("+") if part in known],
            chat_id=chat_id or None,
            task_id=task_id or None,
        )
        if waiting is None:
            return change
        return ProjectChange(
            parts=[part for part in known if part in {*waiting.parts, *change.parts}],
            chat_id=change.chat_id if change.chat_id == waiting.chat_id else None,
            task_id=change.task_id if change.task_id == waiting.task_id else None,
        )

    def _remembered(self, change: ProjectChange) -> None:
        # A view starts to watch before it reads.
        return None

    def _message(
        self, view_id: str, *, change: ProjectChange | None = None, unavailable: bool = False
    ) -> dict[str, Any]:
        said = change or ProjectChange(parts=[])
        return {
            "type": "project_changed",
            "view_id": view_id,
            **said.model_dump(),
            "unavailable": unavailable,
        }
