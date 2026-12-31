"""A controller that works for a remote person is killed, and another one goes on."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import update

import cognis.core.a2a.tasks as tasks_module
from cognis.core.a2a.callers import principal_of
from cognis.store.federation_models import A2ATaskRow
from cognis.store.models import Conversation, DirectTurnRequestRow
from tests.unit import a2a_env
from tests.unit.a2a_env import (
    BOB,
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

TEXT = "What grows in deep shade?"


@pytest.fixture(params=["sqlite", "postgres"])
def here(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Instance]:
    fast_takeover(monkeypatch)
    monkeypatch.setattr(tasks_module, "_GRACE", timedelta(0))
    with instance(request.param, tmp_path, monkeypatch) as running:
        yield running


class Stuck:
    """Replaces a function and never comes back from it."""

    def __init__(self) -> None:
        self.gate = Gate()

    async def __call__(self, *_: Any, **__: Any) -> None:
        await self.gate.wait()


async def turn_ended(controller: Controller) -> None:
    """Wait until the only turn is over, whatever becomes of its task."""
    async with asyncio.timeout(40):
        while True:
            turns = await controller.rows(DirectTurnRequestRow)
            if turns and turns[0].terminal_at is not None:
                return
            await asyncio.sleep(0.05)


@pytest.mark.parametrize("point", ["admission", "start", "inference", "cancellation", "settlement"])
async def test_a_message_is_answered_once_whenever_its_controller_dies(
    here: Instance, point: str
) -> None:
    agent = await here.one.add_agent("gardener", BOB)
    # Nobody else may take the turn before the crash, so the other controller starts later.
    tasks = here.one.tasks
    scheduler = here.one.app.state.turn_scheduler
    stuck = Stuck()
    if point == "admission":
        scheduler.submit_turn = stuck
    elif point == "start":
        scheduler.configure_a2a(stuck)
    elif point == "settlement":
        tasks.settle = stuck
    elif point == "cancellation":
        scheduler.cancel_request = stuck
    inference = Gate()

    async def answer(request: ModelRequest) -> AsyncIterator[Chunk]:
        if request.controller == "controller-1" and point in {"inference", "cancellation"}:
            yield say("Nothing at ")
            await inference.wait()
        yield say("Ferns.")

    here.world.model.answer = answer
    asked = message("crash-1", TEXT)
    first = asyncio.ensure_future(here.one.send(agent, asked))
    if point in {"inference", "cancellation"}:
        await inference.until_reached()
        if point == "cancellation":
            cancel = tasks.cancel(BOB, agent, (await first).task_id)
            cancelling = asyncio.ensure_future(here.one.do(cancel))
    if point != "inference":
        await stuck.gate.until_reached()
    if point == "settlement":
        await turn_ended(here.one)
    await here.one.crash()
    await here.take_over()

    if point == "settlement":
        await here.two.do(here.two.tasks.reconcile())
    elif point == "cancellation":
        cancelling.cancel()
    # The caller got no answer, or does not trust it, and repeats the message.
    sent = await here.two.send(agent, asked)
    done = await here.two.ended(agent, sent.task_id)
    if first.done():
        assert first.result().task_id == sent.task_id
    first.cancel()

    if point == "cancellation":
        assert (done.state, done.answer) == ("canceled", None)
    else:
        assert (done.state, done.answer) == ("completed", "Ferns.")
    task = await here.two.task(sent.task_id)
    [turn] = await here.two.rows(
        DirectTurnRequestRow, DirectTurnRequestRow.conversation_id == task.conversation_id
    )
    assert turn.request_id == task.direct_turn_request_id
    said = [
        event
        for session_id in here.world.intaris.sessions
        for event in here.world.intaris.of_type(session_id, "user_message")
        if TEXT in str(event["data"].get("user_visible_content") or event["data"]["content"])
    ]
    assert len(said) == 1
    expected = {"admission": 1, "start": 1, "inference": 2, "cancellation": 1, "settlement": 1}
    assert len(here.world.model.about(TEXT)) == expected[point]
    assert {request.purpose for request in here.world.model.about(TEXT)} == {"federation"}
    person = f"{principal_of(task)}@federated.invalid"
    asked_as = {subject for path, subject, _ in here.world.mnemory.requests if "/api/" in path}
    assert asked_as == {person}


@pytest.mark.parametrize("tool", ["attach_artifact", "write_deliverable"])
async def test_what_the_agent_made_before_the_crash_is_in_the_result(
    here: Instance, tool: str
) -> None:
    agent = await here.one.add_agent("gardener", BOB, documents=True)
    writing = Gate()

    async def answer(request: ModelRequest) -> AsyncIterator[Chunk]:
        if request.tool_results:
            if request.controller == "controller-1":
                await writing.wait()
            yield say("Here it is.")
        elif tool == "attach_artifact":
            yield call(tool, content_ref=await here.one.make_file(agent))
        else:
            yield call(tool, content="# Ferns", format="markdown", title="Ferns")

    here.world.model.answer = answer
    sent = await here.one.send(agent, message("made-1", TEXT))
    # It has made and presented it, and writes the answer.
    await writing.until_reached()
    await here.one.crash()
    await here.take_over()
    done = await here.two.ended(agent, sent.task_id)
    assert (done.state, done.answer) == ("completed", "Here it is.")
    [file] = done.files
    assert file.name == ("a.csv" if tool == "attach_artifact" else "Ferns")
    # The turn went on where it was, and shows it once.
    assert len(here.world.model.about(TEXT)) == 3
    task = await here.two.task(sent.task_id)
    assert task.artifact_ids == [file.file_id]


async def test_an_accepted_message_is_answered_without_a_repetition(here: Instance) -> None:
    agent = await here.one.add_agent("gardener", BOB)
    # The first thing that happens once the admission is committed.
    stuck = here.one.app.state.turn_scheduler._touch_conversation = Stuck()
    here.world.model.answer = lambda request: [say("Ferns.")]
    sending = asyncio.ensure_future(here.one.send(agent, message("accepted-1", TEXT)))
    await stuck.gate.until_reached()
    await here.one.crash()
    sending.cancel()
    await here.take_over()
    [task] = (await here.two.do(here.two.tasks.list_tasks(BOB, agent))).tasks
    assert (await here.two.ended(agent, task.task_id)).answer == "Ferns."
    assert len(await here.two.rows(DirectTurnRequestRow)) == 1
    assert len(here.world.model.about(TEXT)) == 1


async def test_a_message_that_was_not_accepted_leaves_no_task(here: Instance) -> None:
    agent = await here.one.add_agent("gardener", BOB)
    stuck = here.one.app.state.turn_scheduler.submit_turn = Stuck()
    lost = asyncio.ensure_future(here.one.send(agent, message("lost-1", TEXT)))
    await stuck.gate.until_reached()
    await here.one.crash()
    lost.cancel()
    await here.take_over()
    assert (await here.two.do(here.two.tasks.list_tasks(BOB, agent))).tasks == []

    # Whoever repeats it, whenever and however often, gets its one turn.
    here.world.model.answer = lambda request: [say("Ferns.")]
    views = await asyncio.gather(*(here.two.send(agent, message("lost-1", TEXT)) for _ in range(3)))
    [task_id] = {view.task_id for view in views}
    assert (await here.two.ended(agent, task_id)).answer == "Ferns."
    assert len(here.world.model.about(TEXT)) == 1
    assert len(await here.two.rows(DirectTurnRequestRow)) == 1
    # In the conversation that the lost request had opened.
    assert len(await here.two.rows(Conversation)) == 1


async def test_a_task_ends_also_when_federation_does_not_come_back(
    here: Instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await here.one.add_agent("gardener", BOB)
    here.one.tasks.settle = Stuck()
    here.world.model.answer = lambda request: [say("Ferns.")]
    sent = await here.one.send(agent, message("alone-1", TEXT))
    await turn_ended(here.one)
    await here.one.crash()
    # Without HTTPS an instance has no federation.
    monkeypatch.setattr(a2a_env, "PUBLIC_URL", "http://a.example.org")
    await here.take_over()
    assert here.two.app.state.federation.runtime is None
    async with asyncio.timeout(60):
        while (task := await here.two.task(sent.task_id)).state == "working":
            await asyncio.sleep(0.05)
    assert (task.state, len(task.final_event_ref["parts"])) == ("completed", 1)


async def test_a_turn_does_not_run_when_its_task_ends_meanwhile(here: Instance) -> None:
    agent = await here.one.add_agent("gardener", BOB)
    tasks, agents = here.one.tasks, here.one.app.state.remote_agents
    authorize = agents.authorize

    async def begin(conversation_id: str, request_id: str | None) -> None:
        async def end(*arguments: Any, **options: Any) -> Any:
            async with here.one.app.state.session_factory() as session:
                await session.execute(update(A2ATaskRow).values(state="canceled"))
                await session.commit()
            return await authorize(*arguments, **options)

        agents.authorize = end
        try:
            await tasks.begin_turn(conversation_id, request_id)
        finally:
            agents.authorize = authorize

    here.one.app.state.turn_scheduler.configure_a2a(begin)
    sent = await here.one.send(agent, message("ends-1", TEXT))
    await turn_ended(here.one)
    assert (await here.one.get(agent, sent.task_id)).state == "canceled"
    assert here.world.model.requests == []
