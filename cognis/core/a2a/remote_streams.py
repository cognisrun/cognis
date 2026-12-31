"""Seeing what an agent elsewhere writes while a turn here waits for it (11.4, 11.5).

The turn listens, and everything it hears is only shown. What counts, the result and a
question, the worker of :mod:`cognis.core.a2a.remote_tasks` gets with ``GetTask`` as it does
without a stream. A stream makes it look at once. So a stream that breaks, or that the other
instance does not have, changes nothing but what the person sees meanwhile.

A new stream begins with all of the text as it is then, and it replaces what was shown. That
is why nothing appears twice after a lost one.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Sequence
from contextlib import aclosing
from dataclasses import dataclass
from functools import partial
from time import monotonic, thread_time
from typing import Final

from prometheus_client import Gauge

from cognis.core.a2a.external_agents import ExternalAccess
from cognis.core.a2a.external_requests import ExternalRequests
from cognis.core.a2a.messages import (
    ANY_TOOL,
    MAX_ANSWER_BYTES,
    MAX_ANSWER_CHARS,
    TOOL_WORDS,
    DraftUpdate,
    Remark,
    RemoteTask,
    TaskState,
    agent_path,
)
from cognis.core.a2a_remote import RemoteActivity, RemoteTurnError, RemoteView, ShowRemote
from cognis.core.federation.foreign_content import ForeignText
from cognis.core.federation.foreign_work import foreign_work
from cognis.core.federation.incoming import ItemReference
from cognis.core.federation.service import FederationService
from cognis.core.federation.streams import (
    CHECK_SECONDS,
    SILENCE_SECONDS,
    EventTooLargeError,
    HeldStream,
    StreamLimits,
    StreamPlaces,
    TooManyStreamsError,
    read_events,
)
from cognis.core.federation.transport import FederationStream, FederationUnreachableError
from cognis.core.message_envelope import truncate_to_json_chars
from cognis.providers.a2a import client as protocol

OPEN_STREAMS = Gauge(
    "cognis_a2a_remote_task_streams",
    "Tasks on other instances that turns here follow while they run",
)
# A little longer than the other side holds one open.
LIMITS: Final = StreamLimits(per_person=16, per_instance=128, altogether=512, seconds=3700.0)
_MAX_STREAM_BYTES: Final = 64 * 1024 * 1024
_MAX_CARD_BYTES: Final = 256 * 1024
_CARD_SECONDS: Final = 600.0
_MAX_CARDS: Final = 1000
# Between two changes on the screen, and between two hints for the worker. What takes long to
# clean is shown less often, so that a stream needs only a small part of a processor.
_SHOW_SECONDS: Final = 0.2
_PAUSE_PER_WORK: Final = 10
# The same for reading, once a stream took more than this. An agent that writes for an hour does
# not reach it.
_READ_SECONDS: Final = 2.0
_HINT_SECONDS: Final = 1.0
# How long text stays that no stream confirms any more, and how often unchanged text is shown.
_CONFIRM_SECONDS: Final = 3.0
_REPEAT_SECONDS: Final = 5.0
# Before the next stream. The pause doubles until one lasted for a while, whatever came from it.
_FIRST_PAUSE: Final = 1.0
_LONGEST_PAUSE: Final = 60.0
_STEADY_SECONDS: Final = 10.0
_WORDS: Final = frozenset(TOOL_WORDS.values())


def clean_answer(text: ForeignText, value: str) -> str:
    """Make an answer, or its beginning, safe to show here as Markdown of the own page.

    Always takes all of the text, because a link or markup can arrive in pieces.
    """
    content = text.text(value[:MAX_ANSWER_CHARS].replace("\0", ""))
    shortened = truncate_to_json_chars(content, MAX_ANSWER_CHARS)
    if shortened is None and len(value) <= MAX_ANSWER_CHARS:
        return content
    return f"{content if shortened is None else shortened}\n\n…"


@dataclass(frozen=True, slots=True)
class FollowedTask:
    """A task on another instance, and how to ask about the message that it belongs to."""

    email: str
    agent_id: str
    task_id: str
    # Returns what gives access now, or raises :class:`RemoteTurnError`.
    access: Callable[[], Awaitable[ItemReference | ExternalAccess]]
    # Lets the worker look at the task at once.
    look_now: Callable[[], Awaitable[None]]


def _timed[T](clock: Callable[[], float], work: Callable[[], T]) -> tuple[T, float]:
    """Do something in its thread and say how long it took, without the wait for the thread."""
    started = clock()
    return work(), clock() - started


async def _clean_in_turn(
    email: str, origin: str, foreign: ForeignText, text: str
) -> tuple[str, float]:
    clean = partial(clean_answer, foreign, text)
    return await foreign_work(email, origin, _timed, monotonic, clean)


class _Screen:
    """What the person sees of one task. A stream changes it, and the next one goes on."""

    def __init__(self) -> None:
        self.news = asyncio.Event()
        self.activity: RemoteActivity | None = None
        # What the agent wrote, by result and in pieces: one can grow by thousands of them.
        self._results: dict[str | None, list[str]] = {}
        self._chars = 0
        self._remark = ""
        self.state: TaskState | None = None
        self.look = False
        self.over = False
        # When the stream opened that says this. None while there is none.
        self.open_since: float | None = None
        # Since when nobody says any more whether the text still holds. None while a stream does.
        self._unconfirmed_since: float | None = 0.0
        self._clean: Callable[[str], Awaitable[tuple[str, float]]] | None = None
        self._cleaned = ("", "")
        self._painted: tuple[str, RemoteActivity | None] = ("", None)
        self._painted_at = 0.0
        # What reading took. It counts less and less, by a tenth of the time that went by.
        self._read_seconds = 0.0
        self._read_at = monotonic()

    @property
    def text(self) -> str:
        """What the agent wrote until now."""
        for pieces in self._results.values():
            pieces[:] = ["".join(pieces)]
        return "\n\n".join(text for [text] in self._results.values() if text) or self._remark

    def _forget(self) -> None:
        self._results, self._chars, self._remark = {}, 0, ""

    def new_stream(self, clean: Callable[[str], Awaitable[tuple[str, float]]]) -> None:
        """What comes next is all of the text, whatever it says.

        ``clean`` cleans it, and says how many seconds that took.
        """
        self._clean = clean
        self.open_since = monotonic()

    def lost(self) -> None:
        """The stream ended. Its text stays for a moment, because the next one comes at once."""
        if self._unconfirmed_since is None:
            self._unconfirmed_since = monotonic()
        self.activity = None
        self.news.set()

    def patience(self) -> float:
        """Return when to look again although nothing new was said."""
        if self._unconfirmed_since is None or not (self._chars or self._remark):
            return _REPEAT_SECONDS
        return max(self._unconfirmed_since + _CONFIRM_SECONDS - monotonic(), 0.0)

    async def rest(self, seconds: float) -> None:
        """Wait after reading an event took so long, if this agent makes a lot of work."""
        now = monotonic()
        before = max(self._read_seconds - (now - self._read_at) / _PAUSE_PER_WORK, 0.0)
        self._read_seconds, self._read_at = before + seconds, now
        await asyncio.sleep(max(self._read_seconds - _READ_SECONDS, 0.0) * _PAUSE_PER_WORK)

    async def paint(self, show: ShowRemote) -> float:
        """Show it as it is now, unless the answer itself comes next. Returns the seconds."""
        if self.patience() <= 0:
            # The other instance can have taken it back.
            self._forget()
        now = text, activity = self.text, self.activity
        # What did not change is repeated for pages on other controllers: they were opened since,
        # or their controller missed something, such as that text was taken back.
        due = (
            self._painted_at > 0
            and monotonic() - self._painted_at >= _REPEAT_SECONDS
            and (self._unconfirmed_since is None or not text)
        )
        if self._clean is None or self.over or (now == self._painted and not due):
            return 0.0
        spent = 0.0
        if self._cleaned[0] != text:
            cleaned, spent = await self._clean(text)
            self._cleaned = text, cleaned
        await show(RemoteView(self._cleaned[1], activity))
        self._painted, self._painted_at = now, monotonic()
        return spent

    def take(self, update: RemoteTask | DraftUpdate | Remark) -> None:
        """Note what the other instance says."""
        if isinstance(update, RemoteTask):
            asks = TaskState.INPUT_REQUIRED
            self.look = self.look or update.is_over or asks in {self.state, update.state}
            self.over = update.is_over
            self.state = update.state
            self.activity = _activity(update)
        else:
            if self._unconfirmed_since is not None:
                self._forget()
                self._unconfirmed_since = None
            if isinstance(update, Remark):
                self._remark = update.text
            else:
                self._write(update)
        self.news.set()

    def _write(self, update: DraftUpdate) -> None:
        if update.result is None and not update.appends:
            self._forget()
        pieces = self._results.setdefault(update.result, [])
        if not update.appends:
            self._chars -= sum(map(len, pieces))
            pieces.clear()
        # The reader of an external agent limits all of its results together, and what is too much
        # now can be seen once an earlier one got shorter.
        if update.result is not None or self._chars <= MAX_ANSWER_CHARS:
            self._chars += len(update.text)
            pieces.append(update.text)


class RemoteStreams:
    """The streams from other instances that this replica holds open."""

    def __init__(
        self,
        federation: FederationService,
        external: ExternalRequests | None = None,
        limits: StreamLimits = LIMITS,
    ) -> None:
        """``limits`` bound them here, whatever the other instances allow."""
        self.limits = limits
        self._federation = federation
        self._external = external
        self._places: StreamPlaces[HeldStream] = StreamPlaces(OPEN_STREAMS)
        # Which agents offer streams, and when their card said so.
        self._cards: dict[tuple[str, str], tuple[float, bool]] = {}

    async def follow(self, task: FollowedTask, show: ShowRemote) -> None:
        """Show what happens with a task until it ended or the caller cancels this."""
        screen = _Screen()
        async with asyncio.TaskGroup() as group:
            painting = group.create_task(
                _keep_painting(screen, task, show), name=f"a2a-show:{task.task_id}"
            )
            await self._keep_listening(task, screen)
            painting.cancel()
        if screen.look or screen.over:
            await task.look_now()

    async def _keep_listening(self, task: FollowedTask, screen: _Screen) -> None:
        pause = _FIRST_PAUSE
        while not screen.over:
            screen.open_since = None
            try:
                await self._listen(task, screen)
            except RemoteTurnError:
                # The access ended. The turn finds out by itself.
                return
            except (
                FederationUnreachableError,
                protocol.InvalidAnswerError,
                EventTooLargeError,
                TooManyStreamsError,
            ):
                pass
            screen.lost()
            if not screen.over:
                if (
                    screen.open_since is not None
                    and monotonic() - screen.open_since >= _STEADY_SECONDS
                ):
                    pause = _FIRST_PAUSE
                await asyncio.sleep(pause)
                pause = min(pause * 2, _LONGEST_PAUSE)

    async def _listen(self, task: FollowedTask, screen: _Screen) -> None:
        """Follow one stream to its end, if there is one."""
        item = await task.access()
        place = HeldStream(task.email, item.origin, CHECK_SECONDS)
        self._places.take(place, self.limits)
        try:
            stream = await self._open(task, item)
            if stream is None:
                return
            read = _reader(task, item)
            try:
                if stream.status != 200:
                    # It can be over, or the other instance has no streams any more.
                    self._cards.pop((item.origin, task.agent_id), None)
                    await task.look_now()
                    return
                foreign = ForeignText(item.origin, here=item.here)
                screen.new_stream(partial(_clean_in_turn, task.email, item.origin, foreign))
                # Neither side holds one open for longer. The next one goes on.
                with contextlib.suppress(TimeoutError):
                    async with (
                        asyncio.timeout(self.limits.seconds),
                        aclosing(read_events(stream, MAX_ANSWER_BYTES)) as events,
                    ):
                        async for event in events:
                            updates, seconds = await foreign_work(
                                task.email,
                                item.origin,
                                _timed,
                                # Of a processor, however busy it is.
                                thread_time,
                                partial(read, event),
                            )
                            for update in updates:
                                screen.take(update)
                            if screen.over:
                                break
                            await screen.rest(seconds)
            finally:
                await stream.aclose()
        finally:
            self._places.give_back(place)

    async def _open(
        self, task: FollowedTask, item: ItemReference | ExternalAccess
    ) -> FederationStream | None:
        """Start to listen, or return None if the agent has no streams."""
        if isinstance(item, ExternalAccess):
            if self._external is None or not item.streaming:
                return None
            return await self._external.open_events(
                item,
                task.task_id,
                max_response_bytes=_MAX_STREAM_BYTES,
                silence=SILENCE_SECONDS,
            )
        runtime = self._federation.runtime
        if runtime is None or not await self._offers_streams(task.email, item, task.agent_id):
            return None
        return await runtime.client.open_events(
            item.origin,
            f"{agent_path(task.agent_id)}/tasks/{task.task_id}:subscribe",
            max_response_bytes=_MAX_STREAM_BYTES,
            subject=item.reader,
            silence=SILENCE_SECONDS,
            headers=protocol.HEADERS,
        )

    async def _offers_streams(self, email: str, item: ItemReference, agent_id: str) -> bool:
        """Read the card of an agent, and remember for a while what it said."""
        key = (item.origin, agent_id)
        known = self._cards.get(key)
        if known is not None and monotonic() - known[0] < _CARD_SECONDS:
            return known[1]
        assert self._federation.runtime is not None
        answer = await self._federation.runtime.client.request(
            item.origin,
            "GET",
            f"{agent_path(agent_id)}/agent-card.json",
            subject=item.reader,
            headers=protocol.HEADERS,
            max_response_bytes=_MAX_CARD_BYTES,
        )
        if answer.status != 200:
            return False
        offers = await foreign_work(email, item.origin, protocol.offers_streams, answer.body)
        if len(self._cards) >= _MAX_CARDS:
            self._cards.clear()
        self._cards[key] = (monotonic(), offers)
        return offers


def _reader(
    task: FollowedTask, item: ItemReference | ExternalAccess
) -> Callable[[bytes], Sequence[RemoteTask | DraftUpdate | Remark]]:
    """Return what reads the events of one stream."""
    if isinstance(item, ExternalAccess):
        return item.endpoint.reader(task.task_id).read

    def read(event: bytes) -> Sequence[RemoteTask | DraftUpdate | Remark]:
        update = protocol.parse_event(event, task.task_id)
        return () if update is None else (update,)

    return read


async def _keep_painting(screen: _Screen, task: FollowedTask, show: ShowRemote) -> None:
    """Bring changes to the screen, a few times a second however many there are."""
    hinted = -_HINT_SECONDS
    while True:
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(screen.patience()):
                await screen.news.wait()
        screen.news.clear()
        if screen.look and monotonic() - hinted >= _HINT_SECONDS:
            screen.look = False
            hinted = monotonic()
            await task.look_now()
        spent = await screen.paint(show)
        await asyncio.sleep(max(_SHOW_SECONDS, spent * _PAUSE_PER_WORK))
        if screen.look:
            screen.news.set()


def _activity(task: RemoteTask) -> RemoteActivity | None:
    """Take only words that this side knows."""
    working_on = [word if word in _WORDS else ANY_TOOL for word in task.working_on[:8]]
    if not working_on and not task.waits_for_owner:
        return None
    return RemoteActivity(
        working_on=list(dict.fromkeys(working_on)), waits_for_owner=task.waits_for_owner
    )
