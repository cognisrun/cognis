"""What a remote person sees of a task while it runs, on real controllers."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import delete

from cognis.core.a2a.access_keys import KeyCaller
from cognis.core.a2a.agents import Caller
from cognis.core.a2a.live_answers import HOLD_CHARS
from cognis.core.a2a.messages import TaskState
from cognis.core.a2a.task_streams import AnswerText, TaskStream
from cognis.core.a2a.tasks import TaskView
from cognis.core.federation.streams import AccessEndedError, StreamLimits, TooManyStreamsError
from cognis.core.notifications import NotificationType
from cognis.store.federation_models import (
    FederatedPrincipalRow,
    FederationGrantRow,
    FederationUserBlockRow,
)
from cognis.store.queries import disable_user, enable_user, update_agent
from tests.unit.a2a_env import (
    BOB,
    OWNER,
    Chunk,
    Controller,
    Gate,
    Instance,
    ModelRequest,
    call,
    fast_takeover,
    instance,
    message,
    say,
)
from tests.unit.test_a2a_questions import answer, asks, configure

LONG = "This text is long enough to leave. " * 8
assert len(LONG) > HOLD_CHARS


def think(text: str) -> Chunk:
    """A piece of what the model thinks."""
    return {"choices": [{"delta": {"reasoning_content": text}}]}


class Listener:
    """Follows a task on one controller, like the route does."""

    def __init__(
        self,
        controller: Controller,
        agent: str,
        task_id: str,
        caller: Caller | KeyCaller = BOB,
    ) -> None:
        self.heard: list[TaskView | AnswerText | None] = []
        self._caller = caller
        self._controller = controller
        self._agent = agent
        self._task_id = task_id
        self.stream: TaskStream | None = None
        self.listening = asyncio.ensure_future(controller.do(self._listen()))

    async def _listen(self) -> None:
        view = await self._controller.tasks.get(BOB, self._agent, self._task_id)
        streams = self._controller.app.state.a2a_task_streams
        self.stream = streams.open(self._caller, self._agent, view)
        try:
            async for update_ in self.stream.updates():
                self.heard.append(update_)
        finally:
            self.stream.close()

    @property
    def views(self) -> list[TaskView]:
        return [item for item in self.heard if isinstance(item, TaskView)]

    @property
    def text(self) -> str:
        """The answer as somebody reads it who applies every update."""
        text = ""
        for item in self.heard:
            if isinstance(item, AnswerText):
                text = text + item.text if item.appends else item.text
        return text

    async def until(self, reached: Callable[[], bool], seconds: float = 40) -> None:
        async with asyncio.timeout(seconds):
            while not reached():
                assert not self.listening.done() or reached(), self.heard
                await asyncio.sleep(0.02)


@pytest.fixture(scope="module", params=["sqlite", "postgres"])
def here(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[Instance]:
    with (
        pytest.MonkeyPatch.context() as patch,
        instance(request.param, tmp_path_factory.mktemp("a2a"), patch) as running,
    ):
        asyncio.run(configure(running.one, "federation.a2a_tasks_per_principal_per_hour", 1000))
        yield running


async def start(
    here: Instance, agent: str, text: str, script: Callable[[ModelRequest], AsyncIterator[Chunk]]
) -> Listener:
    here.world.model.answer = script
    sent = await here.one.send(agent, replace(message(text, text), takes_questions=True))
    return Listener(here.one, agent, sent.task_id)


async def test_the_answer_is_seen_while_it_is_written_and_nothing_else(here: Instance) -> None:
    agent = await here.one.add_agent("writer", BOB)
    steps = [Gate() for _ in range(4)]

    async def script(request: ModelRequest) -> AsyncIterator[Chunk]:
        if len(request.tool_results) == 0:
            yield think("PRIVATE THOUGHT " * 40)
            yield say("PRIVATE REMARK")
            await steps[0].wait()
            yield call("get_current_datetime")
        elif len(request.tool_results) == 1:
            yield say("Let me look at more. " + LONG)
            await steps[1].wait()
            yield call("get_current_datetime", timezone="Europe/Prague")
        else:
            yield say(LONG)
            await steps[2].wait()
            yield say("Ferns ")
            await steps[3].wait()
            yield say("grow there.")

    listener = await start(here, agent, "write-1", script)
    await steps[0].until_reached()
    await listener.until(lambda: bool(listener.views))
    steps[0].opened.set()
    # A longer text before a tool is seen for a moment, and taken back.
    await listener.until(lambda: listener.text.startswith("Let me look"))
    steps[1].opened.set()
    await listener.until(lambda: listener.text == LONG)
    steps[2].opened.set()
    await listener.until(lambda: listener.text == LONG + "Ferns ")
    steps[3].opened.set()
    await listener.listening

    first, last = listener.heard[0], listener.heard[-1]
    assert isinstance(first, TaskView) and isinstance(last, TaskView)
    assert (last.state, last.answer) == (TaskState.COMPLETED, LONG + "Ferns grow there.")
    # Whoever did not listen gets the same.
    assert await here.one.get(agent, last.task_id) == last
    texts = [item for item in listener.heard if isinstance(item, AnswerText)]
    assert AnswerText("", appends=False) in texts
    assert AnswerText("Ferns ", appends=True) in texts
    said = repr(listener.heard)
    assert "PRIVATE" not in said and "Prague" not in said and "get_current" not in said
    assert {tuple(view.working_on) for view in listener.views} <= {(), ("date and time",)}


async def test_a_short_answer_and_a_question_and_the_owner(here: Instance) -> None:
    agent = await here.one.add_agent("talker", BOB)
    gate = Gate()

    async def script(request: ModelRequest) -> AsyncIterator[Chunk]:
        if not request.tool_results:
            for chunk in asks(request):
                yield chunk
            return
        await gate.wait()
        yield say("Saturday it is.")

    listener = await start(here, agent, "talk-1", script)
    await listener.until(
        lambda: listener.views[-1:] != [] and listener.views[-1].question is not None
    )
    waiting = listener.views[-1]
    assert waiting.state is TaskState.INPUT_REQUIRED
    await here.one.send(agent, answer("talk-1-answer", waiting))
    await listener.until(lambda: listener.views[-1].state is TaskState.WORKING, 4)

    task = await here.one.task(waiting.task_id)
    notifications = here.one.app.state.notification_service
    approval = await here.one.do(
        notifications.create(
            notification_type=NotificationType.ESCALATION,
            user_email=OWNER,
            conversation_id=task.conversation_id,
            payload={"tool_name": "SECRET", "reasoning": "SECRET"},
        )
    )
    await listener.until(lambda: listener.views[-1].waits_for_owner)
    await here.one.do(notifications.mark_orphaned(approval.notification_id, reason="done"))
    await listener.until(lambda: not listener.views[-1].waits_for_owner)
    gate.opened.set()
    await listener.listening
    assert listener.views[-1].answer == "Saturday it is."
    said = repr(listener.heard)
    assert "SECRET" not in said and "PRIVATE" not in said


async def revoke(controller: Controller, agent: str) -> None:
    [grant] = await controller.rows(
        FederationGrantRow,
        FederationGrantRow.resource_id == agent,
        FederationGrantRow.status == "active",
    )
    await controller.do(controller.app.state.remote_agents.revoke(OWNER, agent, grant.grant_id))


async def block(controller: Controller, agent: str) -> None:
    [person] = await controller.rows(FederatedPrincipalRow, FederatedPrincipalRow.username == "bob")

    async def write(session: Any) -> None:
        session.add(
            FederationUserBlockRow(
                block_id="fbl_1",
                user_email=OWNER,
                principal_id=person.principal_id,
                created_at=datetime.now(UTC),
            )
        )

    await controller.change(write)


async def switch_off(controller: Controller, agent: str) -> None:
    await configure(controller, "federation.mode", "off")


async def disable_owner(controller: Controller, agent: str) -> None:
    await controller.change(lambda s: disable_user(s, OWNER, disabled_by="admin@example.com"))


async def disable_agent(controller: Controller, agent: str) -> None:
    await controller.change(lambda s: update_agent(s, agent, updates={"status": "disabled"}))


async def restore(controller: Controller) -> None:
    await controller.change(lambda s: enable_user(s, OWNER))
    await controller.change(lambda s: s.execute(delete(FederationUserBlockRow)))
    await configure(controller, "federation.mode", "open")


@pytest.mark.parametrize("end", [revoke, block, switch_off, disable_owner, disable_agent])
async def test_a_stream_ends_with_the_access_and_says_nothing_after_it(
    here: Instance, end: Callable[[Controller, str], Awaitable[None]]
) -> None:
    agent = await here.one.add_agent(f"ends-{end.__name__}", BOB)
    gate = Gate()

    async def script(_: ModelRequest) -> AsyncIterator[Chunk]:
        yield say(LONG)
        await gate.wait()
        yield say("AFTER THE END")

    listener = await start(here, agent, f"ends-{end.__name__}", script)
    await listener.until(lambda: listener.text == LONG)
    try:
        await end(here.one, agent)
        gate.opened.set()
        await asyncio.wait_for(asyncio.shield(listener.listening), 10)
        assert "AFTER THE END" not in repr(listener.heard)
    finally:
        await restore(here.one)


@pytest.mark.parametrize(("end", "check_seconds"), [(revoke, 15.0), (block, 0.1)])
async def test_a_part_that_waits_for_the_connection_is_taken_back(
    here: Instance, end: Callable[[Controller, str], Awaitable[None]], check_seconds: float
) -> None:
    """At once after a revoke, and at the next regular look otherwise."""
    agent = await here.one.add_agent(f"slow-{end.__name__}", BOB)
    gate = Gate()

    async def script(_: ModelRequest) -> AsyncIterator[Chunk]:
        yield say(LONG)
        await gate.wait()
        yield say("Done.")

    listener = await start(here, agent, f"slow-{end.__name__}", script)
    await listener.until(lambda: bool(listener.views))
    await listener.until(lambda: listener.stream is not None)
    stream = listener.stream
    assert stream is not None
    assert stream._check_seconds == 15.0
    stream._check_seconds = check_seconds
    blocked = asyncio.Event()

    async def hand_over() -> None:
        async def send() -> None:
            await blocked.wait()

        await stream.hand_over(send)

    waiting = asyncio.ensure_future(here.one.do(hand_over()))
    await asyncio.sleep(0.5)
    assert not waiting.done()
    try:
        await end(here.one, agent)
        with pytest.raises(AccessEndedError):
            await asyncio.wait_for(waiting, 10)
    finally:
        await restore(here.one)
        gate.opened.set()


async def test_a_task_never_shows_the_text_of_the_one_before(
    here: Instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await here.one.add_agent("next", BOB)
    live = here.one.app.state.a2a_task_streams.live
    # As on a replica that did not hear yet that the first task ended.
    monkeypatch.setattr(live, "end", lambda _: None)
    here.world.model.answer = lambda _: [say("The first answer.")]
    first = await here.one.send(agent, message("next-1", "next-1"))
    await here.one.ended(agent, first.task_id)
    assert live.text(first.task_id) == "The first answer."
    gate = Gate()
    here.world.model.answer = gate.answer(say("The second one."))
    second = await here.one.send(
        agent, replace(message("next-2", "next-2"), context_id=first.context_id)
    )
    listener = Listener(here.one, agent, second.task_id)
    await gate.until_reached()
    await listener.until(lambda: bool(listener.views))
    gate.opened.set()
    await listener.listening
    assert listener.views[-1].answer == "The second one."
    assert "The first answer." not in repr(listener.heard)


@pytest.mark.parametrize("noticed", [True, False])
async def test_a_revoke_holds_back_a_result_that_would_be_the_first_event(
    here: Instance, monkeypatch: pytest.MonkeyPatch, noticed: bool
) -> None:
    """Also when the stream did not hear of the revoke yet."""
    agent = await here.one.add_agent(f"first-{noticed}", BOB)
    here.world.model.answer = lambda _: [say("PRIVATE RESULT")]
    sent = await here.one.send(agent, message(f"first-{noticed}"))
    tasks, streams = here.one.tasks, here.one.app.state.a2a_task_streams
    await here.one.ended(agent, sent.task_id)
    get = tasks.get

    async def follow() -> list[Any]:
        stream = streams.open(BOB, agent, sent)

        async def revoked_meanwhile(*arguments: Any) -> Any:
            result = await get(*arguments)
            await revoke(here.one, agent)
            if noticed:
                async with asyncio.timeout(10):
                    await stream.ended.wait()
            return result

        monkeypatch.setattr(tasks, "get", revoked_meanwhile)
        if not noticed:
            monkeypatch.setattr(streams, "wake", lambda: None)
        try:
            return [update_ async for update_ in stream.updates()]
        finally:
            stream.close()

    assert await here.one.do(follow()) == []


async def test_a_revoke_while_text_is_sent_holds_back_what_would_come_right_after_it(
    here: Instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await here.one.add_agent("both", BOB)
    tasks, streams = here.one.tasks, here.one.app.state.a2a_task_streams
    look = tasks.look
    gate, rest = Gate(), Gate()

    async def script(_: ModelRequest) -> AsyncIterator[Chunk]:
        await gate.wait()
        yield say(LONG)
        await rest.wait()
        yield say("Done.")

    async def look_and_wait_for_the_owner(*arguments: Any) -> Any:
        looked = await look(*arguments)
        waits = bool(streams.live.text(arguments[2]))
        return replace(looked, view=replace(looked.view, waits_for_owner=waits))

    here.world.model.answer = script
    sent = await here.one.send(agent, message("both-1"))
    monkeypatch.setattr(tasks, "look", look_and_wait_for_the_owner)
    # The stream did not hear of the revoke yet.
    monkeypatch.setattr(streams, "wake", lambda: None)

    async def follow() -> list[Any]:
        stream = streams.open(BOB, agent, sent)
        updates = stream.updates()
        try:
            assert isinstance(await anext(updates), TaskView)
            gate.opened.set()
            text = await anext(updates)
            while not isinstance(text, AnswerText) or not text.text:
                text = await anext(updates)
            await revoke(here.one, agent)
            return [update_ async for update_ in updates]
        finally:
            stream.close()

    try:
        assert await here.one.do(follow()) == []
    finally:
        rest.opened.set()


async def test_text_that_is_taken_back_during_a_look_is_not_sent(
    here: Instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await here.one.add_agent("quick", BOB)
    live, tasks = here.one.app.state.a2a_task_streams.live, here.one.tasks
    look = tasks.look

    async def look_and_withdraw(caller: Any, agent_id: str, task_id: str) -> Any:
        looked = await look(caller, agent_id, task_id)
        if live.text(task_id) == LONG:
            live._drafts[task_id].withdraw()
        return looked

    monkeypatch.setattr(tasks, "look", look_and_withdraw)
    gate = Gate()

    async def script(request: ModelRequest) -> AsyncIterator[Chunk]:
        if not request.tool_results:
            await gate.wait()
            yield say(LONG)
            await asyncio.sleep(1)
            yield call("get_current_datetime")
        else:
            yield say("Now.")

    listener = await start(here, agent, "quick-1", script)
    await listener.until(lambda: bool(listener.views))
    gate.opened.set()
    await listener.listening
    assert listener.views[-1].answer == "Now." and LONG not in repr(listener.heard)


async def test_a_reader_that_takes_nothing_does_not_hold_up_the_agent(here: Instance) -> None:
    agent = await here.one.add_agent("patient", BOB)
    streams = here.one.app.state.a2a_task_streams
    gate = Gate()

    async def script(_: ModelRequest) -> AsyncIterator[Chunk]:
        await gate.wait()
        for _ in range(200):
            yield say("A piece of the answer. ")

    here.world.model.answer = script
    sent = await here.one.send(agent, message("patient-1"))

    async def take_only_the_first() -> Any:
        updates = streams.open(BOB, agent, sent).updates()
        await anext(updates)
        return updates

    updates = await here.one.do(take_only_the_first())
    gate.opened.set()
    done = await here.one.ended(agent, sent.task_id)
    assert (done.answer or "").count("A piece of the answer.") == 200
    # It gets the end in one part, not everything that it missed.
    last = await here.one.do(anext(updates))
    assert last == await here.one.get(agent, sent.task_id)
    await here.one.do(updates.aclose())


async def test_streams_are_bounded_and_a_new_one_replaces_the_last(here: Instance) -> None:
    agent = await here.one.add_agent("bounded", BOB)
    gate = Gate()

    async def script(_: ModelRequest) -> AsyncIterator[Chunk]:
        await gate.wait()
        yield say("Done.")

    first = await start(here, agent, "bounded-1", script)
    await first.until(lambda: bool(first.views))
    second = Listener(here.one, agent, first.views[0].task_id)
    await asyncio.wait_for(first.listening, 10)
    await second.until(lambda: bool(second.views))

    streams = here.one.app.state.a2a_task_streams
    full, streams.limits = streams.limits, StreamLimits(per_person=1)
    other = await here.one.send(agent, message("bounded-2"))

    async def open_another() -> None:
        streams.open(BOB, agent, other)

    with pytest.raises(TooManyStreamsError):
        await here.one.do(open_another())
    streams.limits = full
    gate.opened.set()
    await second.listening
    assert second.views[-1].answer == "Done."
    assert not [s for s in streams._places.held if s.agent_id == agent]


async def test_nothing_of_the_database_is_held_while_a_stream_waits(here: Instance) -> None:
    agent = await here.one.add_agent("idle", BOB)
    gate = Gate()

    async def script(_: ModelRequest) -> AsyncIterator[Chunk]:
        await gate.wait()
        yield say("Done.")

    listener = await start(here, agent, "idle-1", script)
    await listener.until(lambda: bool(listener.views))
    async with asyncio.timeout(20):
        while here.one._in_use:
            await asyncio.sleep(0.005)
    gate.opened.set()
    await listener.listening


@pytest.fixture(params=["sqlite", "postgres"])
def two(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Instance]:
    """Two controllers that Redis connects."""
    if not (url := os.environ.get("COGNIS_TEST_REDIS_URL")):
        pytest.skip("COGNIS_TEST_REDIS_URL is not configured")
    fast_takeover(monkeypatch)
    with instance(request.param, tmp_path, monkeypatch, url) as running:
        running.start()
        yield running


async def test_text_is_taken_back_also_when_redis_loses_that(
    two: Instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await two.one.add_agent("lossy", BOB)
    first, second = Gate(), Gate()

    async def script(request: ModelRequest) -> AsyncIterator[Chunk]:
        if not request.tool_results:
            yield say(LONG)
            await first.wait()
            yield call("get_current_datetime")
        else:
            await second.wait()
            yield say("Now.")

    two.world.model.answer = script
    sent = await two.one.send(agent, message("lossy-1"))
    await first.until_reached()
    runs = two.world.model.requests[0].controller
    [there] = [controller for controller in two.controllers if controller.name == runs]
    [here] = [controller for controller in two.controllers if controller.name != runs]
    listener = Listener(here, agent, sent.task_id)
    await listener.until(lambda: listener.text == LONG)
    lost: list[bytes] = []

    async def lose(payload: bytes, **_: Any) -> None:
        lost.append(payload)

    with monkeypatch.context() as patch:
        patch.setattr(there.app.state.a2a_task_streams.live._fanout, "publish", lose)
        first.opened.set()
        async with asyncio.timeout(20):
            while not any(b'"text":""' in payload for payload in lost):
                await asyncio.sleep(0.02)
    await second.until_reached()
    await listener.until(lambda: listener.text == "", 15)
    second.opened.set()
    await asyncio.wait_for(listener.listening, 30)
    assert listener.views[-1].answer == "Now."


async def test_another_controller_shows_the_text_and_goes_on_after_a_crash(two: Instance) -> None:
    agent = await two.one.add_agent("gardener", BOB)
    gate = Gate()

    async def script(request: ModelRequest) -> AsyncIterator[Chunk]:
        yield say(f"{request.controller} writes. {LONG}")
        if len(two.world.model.requests) == 1:
            await gate.wait()
        yield say("The end.")

    two.world.model.answer = script
    sent = await two.one.send(agent, message("two-1"))
    await gate.until_reached()
    runs = two.world.model.requests[0].controller
    [there] = [controller for controller in two.controllers if controller.name == runs]
    [here] = [controller for controller in two.controllers if controller.name != runs]
    # Whoever comes late gets what was written before.
    listener = Listener(here, agent, sent.task_id)
    await listener.until(lambda: listener.text == f"{runs} writes. {LONG}")
    await there.crash()
    await two.take_over()
    await asyncio.wait_for(asyncio.shield(listener.listening), 60)
    last = listener.views[-1]
    assert last.state is TaskState.COMPLETED and last.answer is not None
    assert last.answer.endswith("The end.") and runs not in last.answer
    # What the lost turn wrote was taken back, and nothing was added to it.
    texts = [item for item in listener.heard if isinstance(item, AnswerText)]
    assert not texts[1].appends
    assert listener.text in {"", *(last.answer[:n] for n in range(len(last.answer) + 1))}
