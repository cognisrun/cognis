"""Telling members on other instances what changed in an open project (spec section 12).

There is one stream (:mod:`cognis.core.federation.streams`) for a whole project. It is not
fed with what happened here. Whenever something may have changed, it looks at the project
as the person sees it now, by the same reads that answer their requests, and says which parts
differ from what they were told last. So nothing about a private chat or task can show, not
even the moment at which something happened in it.

What happens in chats, tasks and documents wakes the streams of its project. Everything else,
such as a new name or who may see a chat, shows at the regular look.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator
from typing import Any

from prometheus_client import Gauge
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.cluster_signals import ClusterSignalKind
from cognis.core.events import Event, EventBus, EventType
from cognis.core.federation.identity import InstanceOrigin
from cognis.core.federation.project_reads import ProjectReads, ProjectState
from cognis.core.federation.streams import (
    STILL_HERE,
    EndedGrants,
    HeldStream,
    StreamLimits,
    StreamPlaces,
    TooManyStreamsError,
)
from cognis.core.feedback.primitives import FeedbackError
from cognis.logging import get_logger
from cognis.store.models import ArtifactRecordRow, Conversation, DeliverableRow, Task

logger = get_logger(__name__)

OPEN_STREAMS = Gauge(
    "cognis_federation_project_streams",
    "Projects that people on other instances have open and are told about changes",
)

# A look costs a few queries, so there are fewer of these streams than of documents.
_LIMITS = StreamLimits(per_person=16, per_instance=128, altogether=512)
_EVENTS = frozenset(
    {
        EventType.USER_MESSAGE,
        EventType.TURN_COMPLETED,
        EventType.TURN_ERROR,
        EventType.CONVERSATION_UPDATED,
        EventType.TASK_CREATED,
        EventType.TASK_QUEUED,
        EventType.TASK_STARTED,
        EventType.TASK_COMPLETED,
        EventType.TASK_FAILED,
        EventType.TASK_CANCELLED,
        EventType.TASK_PAUSED,
    }
)
_SIGNALS = frozenset(
    {
        ClusterSignalKind.CHAT_SCOPE_CHANGED,
        ClusterSignalKind.SIDEBAR_CHANGED,
        ClusterSignalKind.TASK_PROGRESS_CHANGED,
        ClusterSignalKind.LINEAGE_CHANGED,
    }
)
_MAX_AT_ONCE = 500


class ProjectStream(HeldStream):
    """What one person hears about one project. Close it."""

    def __init__(
        self,
        events: ProjectEvents,
        origin: InstanceOrigin,
        username: str,
        grant_id: str,
        project_id: str,
    ) -> None:
        """Use :meth:`ProjectEvents.open`."""
        super().__init__(f"{username}@{origin}", str(origin), events.limits.check_seconds)
        self.reader = (origin, username, grant_id)
        self.grant_id = grant_id
        self.project_id = project_id
        self._events = events
        self._news = asyncio.Event()
        # The first thing it says is that everything may be new, so nothing is missed between
        # two streams.
        self._news.set()

    def look(self) -> None:
        """Look again soon. Never waits for the reader."""
        self._news.set()

    def end(self) -> None:
        """Send nothing more, not even what is waiting."""
        super().end()
        self._news.set()

    def close(self) -> None:
        """Give the place back."""
        self._events.forget(self)

    async def allowed(self) -> bool:
        """Whether the person still takes part in the project."""
        return await self._events.reads.project_of(*self.reader) is not None

    async def parts(self) -> AsyncIterator[bytes]:
        """Yield the stream as server-sent events, until its time or the access is over."""
        limits = self._events.limits
        loop = asyncio.get_running_loop()
        ends = loop.time() + limits.seconds
        due = loop.time() + limits.check_seconds
        told: ProjectState | None = None
        while loop.time() < ends:
            await self._next(min(ends, due))
            if self.ended.is_set():
                return
            state = await self._events.reads.state(*self.reader)
            if state is None or self.ended.is_set():
                return
            change = state.since(told)
            told = state
            if change is not None:
                yield f"data: {change.model_dump_json()}\n\n".encode()
            elif loop.time() >= due:
                yield STILL_HERE
            else:
                # Something happened that the person does not see. The next sign of life comes
                # when it would have come anyway, or its delay would tell them.
                await self._rest(until=due)
                continue
            due = loop.time() + limits.check_seconds
            await self._rest(until=ends)

    async def _next(self, until: float) -> None:
        """Wait for news, or for a moment on the clock of the loop."""
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(max(until - asyncio.get_running_loop().time(), 0)):
                await self._news.wait()
        self._news.clear()

    async def _rest(self, until: float) -> None:
        """Let the changes of the next moment become one, at most until a moment on the clock."""
        left = until - asyncio.get_running_loop().time()
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(max(min(self._events.limits.pause_seconds, left), 0)):
                await self.ended.wait()


class ProjectEvents:
    """The projects that people on other instances have open, as far as this replica tells."""

    def __init__(
        self,
        reads: ProjectReads,
        session_factory: async_sessionmaker[AsyncSession],
        bus: EventBus,
        limits: StreamLimits | None = None,
    ) -> None:
        """``reads`` answers what a person sees; ``bus`` hears what this and other replicas do."""
        self.limits = limits or _LIMITS
        self.reads = reads
        self._session_factory = session_factory
        self._places: StreamPlaces[ProjectStream] = StreamPlaces(OPEN_STREAMS)
        self._ended = EndedGrants(
            session_factory, lambda: [(stream.grant_id, stream) for stream in self._places.held]
        )
        self._bus = bus
        # What something happened in, until its project is known.
        self._chats: set[str] = set()
        self._tasks: set[str] = set()
        self._documents: set[str] = set()
        self._sorting: asyncio.Task[None] | None = None
        bus.subscribe_all(self._happened, resilient=True)

    async def open(
        self, origin: InstanceOrigin, username: str, grant_id: str
    ) -> ProjectStream | None:
        """Start to tell a person about a project. None when they may not know about it.

        A new stream for a grant ends the one before, whose reader may be gone. Raises
        :class:`FeedbackError` when there are too many.
        """
        project_id = await self.reads.project_of(origin, username, grant_id)
        if project_id is None:
            return None
        for other in list(self._places.held):
            if other.grant_id == grant_id:
                other.end()
                self.forget(other)
        stream = ProjectStream(self, origin, username, grant_id, project_id)
        try:
            self._places.take(stream, self.limits)
        except TooManyStreamsError as exc:
            raise FeedbackError(429, "too_many_streams", "Too many projects are open") from exc
        return stream

    def forget(self, stream: ProjectStream) -> None:
        """Stop counting a stream."""
        self._places.give_back(stream)

    def wake(self) -> None:
        """Look for grants that ended. Called when something for other instances was committed."""
        self._ended.wake()

    async def close(self) -> None:
        """End every stream and hear nothing more, because this replica stops."""
        self._bus.unsubscribe_all(self._happened)
        self._places.close()
        await self._ended.close()
        if self._sorting is not None:
            await self._sorting

    async def _happened(self, event: Event) -> None:
        if not self._places.held:
            return
        named: dict[str, Any] = event.data
        if event.type is EventType.CLUSTER_SCOPE_INVALIDATED:
            if event.data.get("kind") not in _SIGNALS:
                return
            named = event.data.get("scope") or {}
        elif event.type not in _EVENTS:
            return
        for kind, ids in (
            ("conversation_id", self._chats),
            ("task_id", self._tasks),
            ("lineage_id", self._documents),
        ):
            if named.get(kind):
                ids.add(str(named[kind]))
        if self._sorting is None or self._sorting.done():
            self._sorting = asyncio.create_task(self._sort(), name="federation-project-news")

    async def _sort(self) -> None:
        """Wake the streams of the projects in which something happened."""
        try:
            while self._chats or self._tasks or self._documents:
                chats, tasks, documents = (
                    [ids.pop() for _ in range(min(len(ids), _MAX_AT_ONCE))]
                    for ids in (self._chats, self._tasks, self._documents)
                )
                projects: set[str | None] = set()
                async with self._session_factory() as session:
                    for column, key, ids in (
                        (Conversation.project_id, Conversation.conversation_id, chats),
                        (Task.project_id, Task.task_id, tasks),
                        (DeliverableRow.project_id, DeliverableRow.lineage_id, documents),
                        (ArtifactRecordRow.project_id, ArtifactRecordRow.lineage_id, documents),
                    ):
                        if ids:
                            projects.update(
                                await session.scalars(select(column).where(key.in_(ids)).distinct())
                            )
                for stream in list(self._places.held):
                    if stream.project_id in projects:
                        stream.look()
        except Exception:
            # Every stream looks regularly anyway, only later.
            logger.exception("Could not find the projects in which something happened")
