"""Following a task while the agent works on it (spec section 11.3).

A stream says how the task is, what the agent writes, and at the end the result. The task's
row stays the truth, and nothing here changes it: a stream that breaks loses only what could
have been seen meanwhile, and the next one begins with everything as it is then.

It looks at the task again before every part, which also asks whether the person still has
access. Between two parts it holds no database session. A slow reader gets fewer and larger
parts, because each one is made from the text as it is at that moment.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncGenerator
from dataclasses import dataclass, replace
from typing import Any, Final

from prometheus_client import Gauge
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.a2a.access_keys import KeyCaller
from cognis.core.a2a.agents import Caller
from cognis.core.a2a.live_answers import LiveAnswers
from cognis.core.a2a.messages import TaskState
from cognis.core.a2a.tasks import A2ATasks, TaskRefusedError, TaskView
from cognis.core.cluster_signals import ClusterSignalKind
from cognis.core.events import Event, EventBus, EventType
from cognis.core.federation.access import SharedType
from cognis.core.federation.streams import HeldStream, StreamLimits, StreamPlaces
from cognis.logging import get_logger
from cognis.store.federation_models import A2ATaskRow, FederationGrantRow

logger = get_logger(__name__)

OPEN_STREAMS = Gauge(
    "cognis_a2a_task_streams", "Tasks that people on other instances follow while they run"
)
LIMITS: Final = StreamLimits(per_person=16, per_instance=128, altogether=512, pause_seconds=0.25)
# Which tools work is read from the event store, so not as often.
_PROGRESS_SECONDS: Final = 1.0
# How long a change can stay unnoticed when no replica told this one about it.
_LOOK_SECONDS: Final = 5.0
WORKING_STATES: Final = frozenset(
    {TaskState.SUBMITTED, TaskState.WORKING, TaskState.INPUT_REQUIRED}
)


@dataclass(frozen=True, slots=True)
class AnswerText:
    """What the agent writes. ``appends``, or replaces everything that was sent before."""

    text: str
    appends: bool


class TaskStream(HeldStream):
    """What one person hears about one task. Close it."""

    def __init__(
        self, streams: TaskStreams, caller: Caller | KeyCaller, agent_id: str, task: TaskView
    ) -> None:
        """Use :meth:`TaskStreams.open`."""
        super().__init__(caller.person, caller.place, streams.limits.check_seconds)
        self.agent_id = agent_id
        self.task_id = task.task_id
        self.news = asyncio.Event()
        # As of the last look, to find the tasks that changed.
        self.version = 0
        self.conversation_id = ""
        self.principal_id = ""
        # Which tools work can have changed. A program hears nothing of them.
        self._tells_tools = not isinstance(caller, KeyCaller)
        self.active = True
        self._streams = streams
        self._caller = caller
        self._reading = contextlib.ExitStack()

    def end(self) -> None:
        """Send nothing more, not even what is waiting."""
        super().end()
        self.news.set()

    async def allowed(self) -> bool:
        """Whether the person may still use the agent."""
        return await self._streams.tasks.may_use(self._caller, self.agent_id)

    async def updates(self) -> AsyncGenerator[TaskView | AnswerText | None]:
        """Yield the task, then what changes, and last the result. None: it is still open."""
        tasks, limits = self._streams.tasks, self._streams.limits
        loop = asyncio.get_running_loop()
        ends = loop.time() + limits.seconds
        silent_until = loop.time() + limits.check_seconds
        progress_due = 0.0
        ask_due = loop.time() + _LOOK_SECONDS
        told: TaskView | None = None
        # The first text is all of it, also when there is none. Whoever listened before to
        # another stream may show something that was taken back since.
        told_text: str | None = None
        working_on: list[str] = []
        self._reading.enter_context(self._streams.live.reading(self.task_id, self.news))
        while loop.time() < ends:
            self.news.clear()
            if loop.time() >= ask_due:
                # A message between replicas can be lost, also one that takes text back.
                ask_due = loop.time() + _LOOK_SECONDS
                self._streams.live.ask(self.task_id)
            if not self._tells_tools:
                self.active = False
            if self.active and self.conversation_id and loop.time() >= progress_due:
                self.active = False
                progress_due = loop.time() + _PROGRESS_SECONDS
                working_on = await tasks.working_on(self.conversation_id)
            # Before the task: its text goes only after it has a result.
            text = self._streams.live.text(self.task_id)
            try:
                looked = await tasks.look(self._caller, self.agent_id, self.task_id)
                if self.ended.is_set():
                    return
                # Before the result is read, so that a revoke meanwhile finds this stream.
                self.version, self.principal_id = looked.version, looked.principal_id
                if looked.view.state not in WORKING_STATES:
                    result = await tasks.get(self._caller, self.agent_id, self.task_id)
                    if await self.allowed() and not self.ended.is_set():
                        yield result
                    return
            except TaskRefusedError:
                # Without access there is nothing to say, and an unreadable result is
                # for ``GetTask`` to get later.
                return
            self.conversation_id = looked.conversation_id
            if not self._streams.live.text(self.task_id).startswith(text):
                # Taken back meanwhile, or the task ended.
                continue
            view = looked.view
            if view.state is TaskState.WORKING and not view.waits_for_owner:
                view = replace(view, working_on=working_on)
            says = False
            if told is not None and text != told_text:
                before = told_text or ""
                appends = bool(before) and text.startswith(before)
                yield AnswerText(text.removeprefix(before) if appends else text, appends)
                told_text = text
                says = True
            if told is None or replace(told, updated_at=view.updated_at) != view:
                if says and not await self.allowed():
                    # The text before this can have waited long for the connection.
                    return
                yield view
                told = view
                says = True
            if not says and loop.time() >= silent_until:
                yield None
                says = True
            if not says:
                waiting = min(silent_until - loop.time(), _LOOK_SECONDS)
                if self.active:
                    waiting = min(waiting, max(progress_due - loop.time(), 0))
                with contextlib.suppress(TimeoutError):
                    async with asyncio.timeout(waiting):
                        await self.news.wait()
                continue
            silent_until = loop.time() + limits.check_seconds
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(limits.pause_seconds):
                    await self.ended.wait()

    def close(self) -> None:
        """Give the place back."""
        self._reading.close()
        self._streams.forget(self)


class TaskStreams:
    """The streams that this replica holds open for people on other instances."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        tasks: A2ATasks,
        live: LiveAnswers,
        event_bus: EventBus,
        limits: StreamLimits = LIMITS,
    ) -> None:
        """``tasks`` answers who may see what, and ``live`` has what is written now."""
        self.tasks = tasks
        self.live = live
        self.limits = limits
        self._session_factory = session_factory
        self._places: StreamPlaces[TaskStream] = StreamPlaces(OPEN_STREAMS)
        self._look_again = False
        self._looking: asyncio.Task[None] | None = None
        event_bus.subscribe(EventType.CLUSTER_SCOPE_INVALIDATED, self._on_scope, resilient=True)

    def open(self, caller: Caller | KeyCaller, agent_id: str, task: TaskView) -> TaskStream:
        """Start to follow a task that the caller may read now.

        A new stream of a person for a task ends the one before, whose reader may be gone.
        Raises :class:`TooManyStreamsError`.
        """
        stream = TaskStream(self, caller, agent_id, task)
        for other in list(self._places.held):
            if (other.person, other.task_id) == (stream.person, stream.task_id):
                other.end()
                self.forget(other)
        self._places.take(stream, self.limits)
        return stream

    async def until_over(
        self, caller: KeyCaller, agent_id: str, task: TaskView, seconds: float
    ) -> TaskView:
        """Wait until a task ended or asks something. Returns it as it is then, or in time.

        Raises like :meth:`A2ATasks.get` when the access ends meanwhile, and
        :class:`TooManyStreamsError`.
        """
        stream = self.open(caller, agent_id, task)
        try:
            async with asyncio.timeout(seconds), contextlib.aclosing(stream.updates()) as updates:
                async for update in updates:
                    if isinstance(update, TaskView):
                        task = update
                        if task.state not in {TaskState.SUBMITTED, TaskState.WORKING}:
                            return task
        except TimeoutError:
            return task
        finally:
            stream.close()
        return await self.tasks.get(caller, agent_id, task.task_id)

    def forget(self, stream: TaskStream) -> None:
        """Stop counting a stream."""
        self._places.give_back(stream)

    def wake(self) -> None:
        """Look for changes. Called when something for other instances was committed."""
        if not self._places.held:
            return
        self._look_again = True
        if self._looking is None or self._looking.done():
            self._looking = asyncio.create_task(self._look(), name="a2a-stream-changes")

    async def close(self) -> None:
        """End every stream and take no new ones, because this replica stops."""
        self._places.close()
        if self._looking is not None:
            await self._looking

    async def _on_scope(self, event: Event) -> None:
        """Hear that something happened in a conversation: a tool, or a decision of its owner."""
        kind = event.data.get("kind")
        if not self._places.held or kind not in {
            ClusterSignalKind.CHAT_SCOPE_CHANGED,
            ClusterSignalKind.NOTIFICATION_STATE_CHANGED,
        }:
            return
        conversation_id = (event.data.get("scope") or {}).get("conversation_id")
        for stream in self._places.held:
            if stream.conversation_id == conversation_id:
                stream.active = True
                stream.news.set()

    async def _look(self) -> None:
        # Two queries for all streams, however many of them there are. Each stream then looks
        # for itself. One with an agent of a project has no grant for the agent, so it is asked.
        try:
            while self._look_again:
                self._look_again = False
                streams = list(self._places.held)
                async with self._session_factory() as session:
                    versions: dict[str, int] = dict(
                        (
                            await session.execute(
                                select(A2ATaskRow.task_id, A2ATaskRow.version).where(
                                    A2ATaskRow.task_id.in_({stream.task_id for stream in streams})
                                )
                            )
                        )
                        .tuples()
                        .all()
                    )
                    granted: set[Any] = set(
                        (
                            await session.execute(
                                select(
                                    FederationGrantRow.principal_id, FederationGrantRow.resource_id
                                ).where(
                                    FederationGrantRow.resource_type == SharedType.AGENT.value,
                                    FederationGrantRow.status == "active",
                                    FederationGrantRow.principal_id.in_(
                                        {stream.principal_id for stream in streams}
                                    ),
                                )
                            )
                        )
                        .tuples()
                        .all()
                    )
                for stream in streams:
                    if versions.get(stream.task_id) != stream.version:
                        stream.news.set()
                    if (
                        stream.principal_id
                        and (stream.principal_id, stream.agent_id) not in granted
                        and not await stream.allowed()
                    ):
                        # At once, because a part can wait for the connection.
                        stream.end()
        except Exception:
            # Every stream looks for itself anyway, only later.
            logger.exception("Could not look for changes of followed tasks")
