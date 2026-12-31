"""What turns for remote people write, as far as it may already leave (spec 11.3).

A model says whether it calls a tool only after its text, so nobody knows while it writes
whether that is the answer or a remark before the next tool. The first characters of every
response are therefore held back, and a response that calls a tool takes back what it wrote:

- text is shown once a response is longer than ``HOLD_CHARS``, or ended without a tool call;
- a tool call, an abandoned response and the next response withdraw it again.

The final answer comes from the canonical events (:mod:`cognis.core.a2a.answers`). What is here
is a preview of it in memory. It follows the same rules, so a preview that was not withdrawn is
the answer or its beginning. The one exception is an answer that the output limit cut off and
that another replica goes on with: there the preview has only the rest.

The turn never waits for a reader. A reader looks at the text as it is now, however much was
written since the last time, and other replicas get it whole, over Redis, a few times a second.
Without Redis only the replica that runs the turn can show it.
"""

from __future__ import annotations

import asyncio
import contextlib
import secrets
from collections.abc import Callable, Iterator
from typing import Final

from pydantic import BaseModel, ConfigDict, ValidationError

from cognis.core.redis_fanout import RedisFanout
from cognis.core.redis_service import RedisService
from cognis.logging import get_logger

logger = get_logger(__name__)

HOLD_CHARS: Final = 240
CHANNEL: Final = "cognis:a2a-live-answer:v1"
# How often others hear of new text, and how much of it they get in a second at most.
_PAUSE_SECONDS: Final = 0.2
_BYTES_PER_SECOND: Final = 512 * 1024
# Drafts of turns that ended here. Their tasks normally end them.
_MAX_DRAFTS: Final = 256
_MAX_GENERATIONS: Final = 4096


class AnswerDraft:
    """The answer that the turns of one task write now. The agent loop fills it."""

    def __init__(self, show: Callable[[str], None]) -> None:
        """``show`` gets all of the text that may leave, whenever that changes."""
        self._show = show
        self._shown = ""
        self._text = ""
        # Where the response that is written now begins. What is before it may leave.
        self._start = 0
        self._writing = False
        # The output limit cut the last response off, so the next one goes on with it.
        self._cut_off = False
        self._replaces = False

    @property
    def goes_on(self) -> bool:
        """Whether the turn that follows continues this answer."""
        return self._cut_off

    def begin_response(self) -> None:
        """A model starts to respond. What it writes replaces a complete answer."""
        if self._writing:
            # The response before was given up.
            self.withdraw()
        self._writing = True
        self._replaces = not self._cut_off
        self._cut_off = False
        self._start = len(self._text)

    def write(self, text: str) -> None:
        """Add text of the response."""
        if not self._writing:
            return
        if self._replaces:
            self._replaces = False
            self._text, self._start = "", 0
        if not self._text:
            # A chat separates two responses of a turn with empty lines.
            text = text.lstrip()
        self._text += text
        held = len(self._text) - self._start <= HOLD_CHARS
        self._update(self._text[: self._start] if held else self._text)

    def withdraw(self) -> None:
        """The response calls a tool or is given up, so nothing until now is the answer."""
        self._text, self._start = "", 0
        self._writing = self._cut_off = False
        self._update("")

    def end_response(self, *, cut_off: bool) -> None:
        """The response ended without a tool call. ``cut_off`` by the output limit."""
        if self._writing:
            self._writing = False
            self._cut_off = cut_off
            self._update(self._text)

    def _update(self, text: str) -> None:
        if text != self._shown:
            self._shown = text
            self._show(text)


class _RelayedText(BaseModel):
    """All of the text that may leave of one task. None asks for it."""

    model_config = ConfigDict(extra="forbid")

    origin: str
    task_id: str
    # Of the turn that writes it. What an earlier one sent can arrive after it.
    generation: int
    text: str | None


class LiveAnswers:
    """The answers that are being written, for the streams that this replica serves."""

    def __init__(self, redis_service: RedisService | None = None) -> None:
        """``redis_service`` connects the replicas. None while there is none."""
        self._fanout = (
            RedisFanout(redis_service, CHANNEL, self.receive)
            if redis_service is not None and redis_service.configured
            else None
        )
        self._origin = secrets.token_urlsafe(12)
        # Of the turns that ran here, the latest last.
        self._drafts: dict[str, AnswerDraft] = {}
        self._texts: dict[str, str] = {}
        # The latest generation that this replica heard of, also after its readers left.
        self._generations: dict[str, int] = {}
        self._readers: dict[str, set[asyncio.Event]] = {}
        # What other replicas did not hear yet, with its generation. None asks them.
        self._news: dict[str, tuple[int, str | None]] = {}
        self._has_news = asyncio.Event()
        self._tasks: list[asyncio.Task[None]] = []

    def draft(self, task_id: str, generation: int) -> AnswerDraft:
        """Return where a turn that starts here writes the answer of its task.

        ``generation`` grows with every turn of the task, and when another replica takes one
        over. Of two that write, only the later one is shown.
        """
        if generation < self._generations.get(task_id, 0):
            return AnswerDraft(lambda _: None)
        self._note(task_id, generation)
        draft = self._drafts.pop(task_id, None)
        if draft is None or not draft.goes_on:
            # Another replica can still show what a turn wrote that died with a third one.
            self._changed(task_id, "")
            draft = self._new_draft(task_id)
        self._drafts[task_id] = draft
        for old in list(self._drafts)[:-_MAX_DRAFTS]:
            self.end(old)
        return draft

    def _new_draft(self, task_id: str) -> AnswerDraft:
        def show(text: str) -> None:
            # Not when a later turn writes elsewhere, and this one did not notice yet.
            if self._drafts.get(task_id) is draft:
                self._changed(task_id, text)

        draft = AnswerDraft(show)
        return draft

    @property
    def task_ids(self) -> set[str]:
        """The tasks whose turns wrote here, until :meth:`end`."""
        return set(self._drafts)

    def end(self, task_id: str) -> None:
        """Forget the text, because the task has its result or none."""
        if self._drafts.pop(task_id, None) is not None:
            self._changed(task_id, "")
            self._clean_up(task_id)

    def text(self, task_id: str) -> str:
        """Return what may leave of the answer now."""
        return self._texts.get(task_id, "")

    @contextlib.contextmanager
    def reading(self, task_id: str, news: asyncio.Event) -> Iterator[None]:
        """Set ``news`` whenever the text changes."""
        if task_id not in self._readers:
            self.ask(task_id)
        readers = self._readers.setdefault(task_id, set())
        readers.add(news)
        try:
            yield
        finally:
            readers.discard(news)
            if not readers:
                del self._readers[task_id]
                self._clean_up(task_id)

    def ask(self, task_id: str) -> None:
        """Let the replica that writes the answer say again what may leave of it now."""
        # Also with a draft here, because another replica may have taken its turn over.
        if task_id not in self._news:
            self._tell_replicas(task_id, None)

    async def start(self) -> None:
        """Exchange texts with the other replicas."""
        if self._fanout is not None and not self._tasks:
            self._tasks = [
                asyncio.create_task(self._publish(self._fanout), name="a2a-live-publish"),
                asyncio.create_task(self._fanout.listen(), name="a2a-live-listen"),
            ]

    async def stop(self) -> None:
        """Stop that. What the others did not get, they do not need."""
        tasks, self._tasks = self._tasks, []
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def receive(self, payload: bytes) -> None:
        """Take a text from another replica, if somebody reads it here."""
        try:
            relayed = _RelayedText.model_validate_json(payload)
        except ValidationError:
            logger.warning("a2a: invalid relayed answer dropped")
            return
        task_id = relayed.task_id
        if relayed.origin == self._origin:
            return
        if relayed.text is None:
            if task_id in self._drafts:
                self._tell_replicas(task_id, self.text(task_id))
            return
        known = self._generations.get(task_id, 0)
        if relayed.generation < known:
            return
        if relayed.generation > known:
            # A turn ran here before, and one that follows it runs there.
            self._drafts.pop(task_id, None)
            self._note(task_id, relayed.generation)
        if task_id in self._readers:
            self._tell_readers(task_id, relayed.text)
        self._clean_up(task_id)

    def _note(self, task_id: str, generation: int) -> None:
        self._generations.pop(task_id, None)
        self._generations[task_id] = generation
        for old in list(self._generations)[:-_MAX_GENERATIONS]:
            del self._generations[old]

    def _clean_up(self, task_id: str) -> None:
        if task_id not in self._drafts and task_id not in self._readers:
            self._texts.pop(task_id, None)

    def _changed(self, task_id: str, text: str) -> None:
        self._tell_readers(task_id, text)
        self._tell_replicas(task_id, text)

    def _tell_replicas(self, task_id: str, text: str | None) -> None:
        if self._tasks:
            self._news[task_id] = self._generations.get(task_id, 0), text
            self._has_news.set()

    def _tell_readers(self, task_id: str, text: str) -> None:
        if text == self.text(task_id):
            return
        if text:
            self._texts[task_id] = text
        else:
            self._texts.pop(task_id, None)
        for news in self._readers.get(task_id, ()):
            news.set()

    async def _publish(self, fanout: RedisFanout) -> None:
        while True:
            await self._has_news.wait()
            self._has_news.clear()
            news, self._news = self._news, {}
            size = 0
            for task_id, (generation, text) in news.items():
                message = _RelayedText(
                    origin=self._origin, task_id=task_id, generation=generation, text=text
                )
                payload = message.model_dump_json().encode()
                size += len(payload)
                await fanout.publish(payload, task_id=task_id)
            await asyncio.sleep(max(_PAUSE_SECONDS, size / _BYTES_PER_SECOND))
