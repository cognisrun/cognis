"""What may leave of an answer while a model writes it."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Any, cast

import pytest

from cognis.core.a2a.live_answers import HOLD_CHARS, AnswerDraft, LiveAnswers

LONG = "word " * 60
"""More than is held back."""
TASK = "a2at_1"


def draft() -> tuple[AnswerDraft, list[str]]:
    shown: list[str] = []
    return AnswerDraft(shown.append), shown


def test_a_short_remark_before_a_tool_never_leaves() -> None:
    writing, shown = draft()
    writing.begin_response()
    for piece in ("Alice is at ", "the doctor at 3, ", "let me check Friday."):
        writing.write(piece)
    writing.withdraw()
    # Some providers go on with text after a tool call.
    writing.write("PRIVATE " + LONG)
    writing.end_response(cut_off=False)
    assert shown == []


def test_a_longer_text_is_live_until_a_tool_call_takes_it_back() -> None:
    writing, shown = draft()
    writing.begin_response()
    writing.write("a" * HOLD_CHARS)
    assert shown == []
    writing.write("b")
    writing.write("c")
    assert shown == ["a" * HOLD_CHARS + "b", "a" * HOLD_CHARS + "bc"]
    writing.withdraw()
    assert shown[-1] == ""
    writing.begin_response()
    writing.write("Friday.")
    assert shown[-1] == ""
    writing.end_response(cut_off=False)
    assert shown[-1] == "Friday."


def test_a_response_that_was_given_up_is_withdrawn_before_the_next_one_says_anything() -> None:
    writing, shown = draft()
    writing.begin_response()
    writing.write(LONG)
    writing.begin_response()
    assert shown == [LONG, ""]
    writing.write("\n\nAgain.")
    writing.end_response(cut_off=False)
    assert shown == [LONG, "", "Again."]


def test_an_answer_goes_on_after_the_output_limit_and_is_replaced_otherwise() -> None:
    writing, shown = draft()
    writing.begin_response()
    writing.write("The first half, ")
    writing.end_response(cut_off=True)
    assert (writing.goes_on, shown) == (True, ["The first half, "])
    writing.begin_response()
    writing.write("and the")
    # The hold is about each response, because this one can still call a tool.
    assert shown == ["The first half, "]
    writing.write(" second.")
    writing.end_response(cut_off=False)
    assert (writing.goes_on, shown[-1]) == (False, "The first half, and the second.")
    # An empty response leaves the answer, as in ``answers.find_answer``.
    writing.begin_response()
    writing.end_response(cut_off=False)
    assert shown[-1] == "The first half, and the second."
    writing.begin_response()
    writing.write("Another answer.")
    writing.end_response(cut_off=False)
    assert shown[-2:] == ["", "Another answer."]


def test_the_next_turn_starts_over_unless_it_continues_the_answer() -> None:
    live = LiveAnswers()
    first = live.draft(TASK, 1)
    first.begin_response()
    first.write("Half")
    first.end_response(cut_off=True)
    assert live.draft(TASK, 1) is first
    first.begin_response()
    first.write(" done")
    first.end_response(cut_off=False)
    assert live.text(TASK) == "Half done"
    assert live.draft(TASK, 1) is not first
    assert live.text(TASK) == ""


class Broker:
    """Redis publish and subscribe for the replicas of a test."""

    configured = True

    def __init__(self) -> None:
        self.queues: list[asyncio.Queue[dict[str, Any]]] = []
        self.sent: list[bytes] = []

    async def publish(self, _: str, message: bytes) -> bool:
        self.sent.append(message)
        for queue in self.queues:
            queue.put_nowait({"data": message})
        return True

    def create_pubsub(self) -> Broker:
        return self

    async def subscribe(self, *_: str) -> bool:
        return True

    async def listen(self) -> AsyncIterator[dict[str, Any]]:
        self.queues.append(queue := asyncio.Queue())
        while True:
            yield await queue.get()

    async def aclose(self) -> None:
        pass


async def until(what: Any, expected: Any) -> None:
    async with asyncio.timeout(5):
        while what() != expected:
            await asyncio.sleep(0.01)


@pytest.fixture
async def replicas() -> AsyncIterator[tuple[Broker, LiveAnswers, LiveAnswers]]:
    broker = Broker()
    here, there = (LiveAnswers(cast(Any, broker)) for _ in range(2))
    await here.start()
    await there.start()
    await until(lambda: len(broker.queues), 2)
    yield broker, here, there
    await here.stop()
    await there.stop()


async def test_another_replica_hears_the_text_and_keeps_it_only_for_a_reader(
    replicas: tuple[Broker, LiveAnswers, LiveAnswers],
) -> None:
    broker, here, there = replicas
    news = asyncio.Event()
    writing = here.draft(TASK, 1)
    writing.begin_response()
    writing.write("held")
    writing.withdraw()
    writing.begin_response()
    with there.reading(TASK, news):
        writing.write(LONG)
        await asyncio.wait_for(news.wait(), 5)
        assert there.text(TASK) == LONG
        for _ in range(50):
            writing.write("more ")
        await until(lambda: there.text(TASK), LONG + "more " * 50)
        # Many pieces became few messages, and what never left is in none.
        assert len(broker.sent) < 10
        assert not any(b"held" in message for message in broker.sent)
        writing.withdraw()
        await until(lambda: there.text(TASK), "")
        writing.begin_response()
        writing.write(LONG)
        await until(lambda: there.text(TASK), LONG)
    assert there.text(TASK) == ""
    # Whoever comes later asks for what was written before.
    with there.reading(TASK, news):
        await until(lambda: there.text(TASK), LONG)
    writing.write("and more")
    await until(lambda: b"and more" in broker.sent[-1], True)
    assert there.text(TASK) == ""


async def test_who_asks_again_gets_what_was_lost_on_the_way(
    replicas: tuple[Broker, LiveAnswers, LiveAnswers], monkeypatch: pytest.MonkeyPatch
) -> None:
    broker, here, there = replicas
    writing = here.draft(TASK, 1)
    writing.begin_response()
    news = asyncio.Event()
    with there.reading(TASK, news):
        writing.write(LONG)
        await until(lambda: there.text(TASK), LONG)
        sent = len(broker.sent)
        queues, broker.queues = broker.queues, []
        writing.withdraw()
        await until(lambda: len(broker.sent), sent + 1)
        broker.queues = queues
        news.clear()
        assert there.text(TASK) == LONG
        there.ask(TASK)
        await until(lambda: there.text(TASK), "")
        assert news.is_set()
        # An answer that says the same wakes nobody.
        news.clear()
        there.ask(TASK)
        await until(lambda: len(broker.sent), sent + 5)
        await asyncio.sleep(0.05)
        assert not news.is_set()


async def test_the_replica_that_runs_the_next_turn_is_heard(
    replicas: tuple[Broker, LiveAnswers, LiveAnswers],
) -> None:
    _, here, there = replicas
    finished = here.draft(TASK, 1)
    finished.begin_response()
    finished.write("The answer before.")
    finished.end_response(cut_off=False)
    with here.reading(TASK, asyncio.Event()):
        following = there.draft(TASK, 2)
        following.begin_response()
        following.write(LONG)
        await until(lambda: here.text(TASK), LONG)
        # That turn is lost with its replica, and here a new one starts.
        here.draft(TASK, 3)
        assert here.text(TASK) == ""


async def test_a_turn_that_takes_over_withdraws_what_a_lost_one_wrote(
    replicas: tuple[Broker, LiveAnswers, LiveAnswers],
) -> None:
    broker, here, there = replicas
    third = LiveAnswers(cast(Any, broker))
    await third.start()
    with there.reading(TASK, asyncio.Event()):
        lost = here.draft(TASK, 1)
        lost.begin_response()
        lost.write(LONG)
        await until(lambda: there.text(TASK), LONG)
        third.draft(TASK, 2)
        await until(lambda: there.text(TASK), "")
    await third.stop()


async def test_a_broken_message_of_another_replica_changes_nothing() -> None:
    live = LiveAnswers()
    with live.reading(TASK, asyncio.Event()):
        for payload in (
            b"{",
            b'{"origin": "x"}',
            b'{"origin":"x","task_id":1,"generation":1,"text":""}',
        ):
            await live.receive(payload)
        assert live.text(TASK) == ""


def test_drafts_that_nobody_ended_do_not_pile_up() -> None:
    live = LiveAnswers()
    for number in range(300):
        writing = live.draft(f"a2at_{number}", 1)
        writing.begin_response()
        writing.write("An answer.")
        writing.end_response(cut_off=False)
    kept = [number for number in range(300) if live.text(f"a2at_{number}")]
    assert kept == list(range(44, 300))


async def test_what_a_lost_turn_still_sends_is_ignored(
    replicas: tuple[Broker, LiveAnswers, LiveAnswers],
) -> None:
    broker, here, there = replicas
    slow = here.draft(TASK, 1)
    slow.begin_response()
    slow.write(LONG)
    await until(lambda: len(broker.sent) > 0 and LONG.encode() in broker.sent[-1], True)
    [late] = [sent for sent in broker.sent if LONG.encode() in sent]
    with there.reading(TASK, asyncio.Event()), here.reading(TASK, asyncio.Event()):
        following = there.draft(TASK, 2)
        await until(lambda: here.text(TASK), "")
        # Its last message comes after the turn that replaced it, and it writes on.
        await there.receive(late)
        slow.write("more")
        assert (here.text(TASK), there.text(TASK)) == ("", "")
        following.begin_response()
        following.write("b" * 300)
        await until(lambda: here.text(TASK), "b" * 300)
        assert there.task_ids == {TASK} and here.task_ids == set()
    there.end(TASK)
    assert not there._texts and not here._texts
    # Also for somebody who begins to read after everybody left.
    with there.reading(TASK, asyncio.Event()):
        await there.receive(late)
        assert there.text(TASK) == ""


async def test_a_replica_that_lost_its_turn_without_hearing_of_it_asks_as_well(
    replicas: tuple[Broker, LiveAnswers, LiveAnswers],
) -> None:
    broker, here, there = replicas
    lost = here.draft(TASK, 1)
    lost.begin_response()
    lost.write(LONG)
    with here.reading(TASK, asyncio.Event()):
        await until(lambda: any(LONG.encode() in sent for sent in broker.sent), True)
        queues, broker.queues = broker.queues, []
        there.draft(TASK, 2)
        await until(lambda: b'"generation":2' in broker.sent[-1], True)
        broker.queues = queues
        assert here.text(TASK) == LONG
        here.ask(TASK)
        await until(lambda: here.text(TASK), "")
        # The one that writes hears the same question and keeps what it has.
        there.ask(TASK)
        await asyncio.sleep(0.5)
        assert there.task_ids == {TASK} and here.task_ids == set()


async def test_a_later_turn_is_noted_also_while_nobody_reads() -> None:
    live = LiveAnswers()

    def relayed(generation: int, text: str) -> bytes:
        message = {"origin": "x", "task_id": TASK, "generation": generation, "text": text}
        return json.dumps(message).encode()

    await live.receive(relayed(2, "new"))
    with live.reading(TASK, asyncio.Event()):
        await live.receive(relayed(1, "old"))
        assert live.text(TASK) == ""
        await live.receive(relayed(2, "new and more"))
        assert live.text(TASK) == "new and more"


def test_a_turn_that_starts_too_late_writes_nothing() -> None:
    live = LiveAnswers()
    current = live.draft(TASK, 5)
    late = live.draft(TASK, 4)
    for writing in (current, late):
        writing.begin_response()
        writing.write(f"{'current' if writing is current else 'late'} {LONG}")
    assert live.text(TASK).startswith("current")
