"""A program with an access key gets the rules of 11.3: one message, one turn, one result.

They are the rules for people on other instances, so the tests are the same. They are imported,
and run here on an instance whose callers have keys (``a2a_env.KeyController``).
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator

import pytest

from cognis.core.a2a.messages import TaskState
from cognis.core.a2a.tasks import A2ATasks
from cognis.core.notifications import NotificationType
from tests.unit.a2a_env import (
    BOB,
    OWNER,
    Chunk,
    Gate,
    Instance,
    KeyController,
    ModelRequest,
    instance,
    message,
    say,
)
from tests.unit.test_a2a_streams import LONG, Listener
from tests.unit.test_a2a_tasks import (
    configure,
    test_a_call_outside_the_profile_is_refused,
    test_a_context_continues_one_conversation_of_its_person,
    test_a_context_works_on_one_message_and_an_agent_on_two,
    test_a_file_is_the_result_of_the_message_that_it_was_made_for,
    test_a_person_can_stop_the_work,
    test_another_text_under_the_same_id_leaves_nothing_behind,
    test_compaction_changes_neither_the_results_nor_whose_memories_they_are,
    test_no_memory_request_names_the_owner,
    test_no_profile_gives_a_remote_person_what_belongs_to_the_owner,
    test_repeats_on_two_controllers_start_one_turn,
    test_the_answer_of_work_in_several_turns_is_the_last_one,
)

__all__ = [
    "test_a_call_outside_the_profile_is_refused",
    "test_a_context_continues_one_conversation_of_its_person",
    "test_a_context_works_on_one_message_and_an_agent_on_two",
    "test_a_file_is_the_result_of_the_message_that_it_was_made_for",
    "test_a_person_can_stop_the_work",
    "test_a_program_hears_nothing_of_tools_and_of_the_owner",
    "test_another_text_under_the_same_id_leaves_nothing_behind",
    "test_compaction_changes_neither_the_results_nor_whose_memories_they_are",
    "test_no_memory_request_names_the_owner",
    "test_no_profile_gives_a_remote_person_what_belongs_to_the_owner",
    "test_repeats_on_two_controllers_start_one_turn",
    "test_the_answer_of_work_in_several_turns_is_the_last_one",
]


async def test_a_program_hears_nothing_of_tools_and_of_the_owner(
    here: Instance, monkeypatch: pytest.MonkeyPatch
) -> None:
    """People on other instances hear that the agent uses a tool or waits for its owner."""
    agent = await here.one.add_agent("private", BOB)
    program = KeyController.programs[agent, BOB.username]
    gate, writes = Gate(), Gate()

    async def script(request: ModelRequest) -> AsyncIterator[Chunk]:
        await gate.wait()
        yield say(LONG)
        await writes.wait()
        yield say("Done.")

    async def busy(*_: object) -> list[str]:
        return ["web search"]

    # There is something to tell from the first look on.
    monkeypatch.setattr(A2ATasks, "working_on", busy)
    here.world.model.answer = script
    sent = await here.one.send(agent, message("private-1"))
    listener = Listener(here.one, agent, sent.task_id, program)
    await gate.until_reached()
    task = await here.one.task(sent.task_id)
    notifications = here.one.app.state.notification_service
    waiting = await here.one.do(
        notifications.create(
            notification_type=NotificationType.ESCALATION,
            user_email=OWNER,
            conversation_id=task.conversation_id,
            payload={"tool_name": "SECRET", "reasoning": "SECRET"},
        )
    )

    # Nobody tells it at once, and not after some looks either.
    await asyncio.sleep(3)
    for controller in (here.one, here.two):
        view = await controller.get(agent, sent.task_id)
        assert (view.state, view.working_on, view.waits_for_owner) == (TaskState.WORKING, [], False)
    await here.one.do(notifications.mark_orphaned(waiting.notification_id, reason="done"))
    gate.opened.set()
    # The text is there as for everybody.
    await listener.until(lambda: listener.text == LONG)
    writes.opened.set()
    await listener.listening
    assert listener.views[-1].answer == f"{LONG}Done."
    assert not any(view.working_on or view.waits_for_owner for view in listener.views)


@pytest.fixture(scope="module", params=["sqlite", "postgres"])
def here(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> Iterator[Instance]:
    path = tmp_path_factory.mktemp("keys")
    with (
        pytest.MonkeyPatch.context() as patch,
        instance(request.param, path, patch, controller=KeyController) as running,
    ):
        running.start()
        asyncio.run(configure(running.one, "a2a_tasks_per_principal_per_hour", 1000))
        yield running
