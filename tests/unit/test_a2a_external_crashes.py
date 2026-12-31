"""The rules for Stop, results and crashes of 11.4 with an agent that is no Cognis (11.5).

What is the same is tested by the same tests: they are imported, and run here with an external
agent behind ``setup``. One thing differs. Such an agent does not have to recognize a message that
arrives twice, so this instance never repeats one that may have arrived.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import event
from sqlalchemy.exc import OperationalError

import cognis.core.a2a.remote_tasks as remote_tasks
from cognis.api.error_sanitizer import sanitize_client_error_detail
from cognis.core.a2a import attachments
from cognis.core.a2a.reasons import EXTERNAL_REASONS, ExternalReason, Reason
from cognis.core.a2a_remote import REMOTE_ANSWER_KEY
from cognis.core.federation.identity import canonicalize_origin
from cognis.core.federation.transport import (
    FederationHttpClient,
    FederationResponse,
    FederationUnreachableError,
)
from cognis.store.federation_models import A2ARemoteTaskRow
from cognis.store.models import ArtifactRecordRow
from cognis.store.queries import list_expired_temporary_artifacts
from tests.unit.a2a_env import OWNER, THERE, fast_takeover, instance
from tests.unit.test_a2a_client_crashes import (
    Elsewhere,
    Setup,
    both_databases,
    once,
    test_a_chat_that_is_deleted_ends_the_message,
    test_a_chat_that_is_deleted_while_the_message_is_on_its_way,
    test_a_controller_that_ends_while_the_agent_works,
    test_a_crash_while_the_answer_is_written,
    test_a_database_that_fails_is_no_deleted_chat,
    test_a_restart_while_a_question_is_open,
    test_a_result_that_crosses_a_stop,
    test_an_answer_that_nobody_waits_for_any_more_does_not_leave,
    test_stop_ends_the_turn_and_the_work_there,
    test_stop_while_the_message_is_on_its_way,
    test_the_task_of_a_message_is_stored_although_the_database_fails,
    worries,
)

__all__ = [
    "test_a_chat_that_is_deleted_ends_the_message",
    "test_a_chat_that_is_deleted_while_the_message_is_on_its_way",
    "test_a_controller_that_ends_while_the_agent_works",
    "test_a_crash_while_the_answer_is_written",
    "test_a_database_that_fails_is_no_deleted_chat",
    "test_a_restart_while_a_question_is_open",
    "test_a_result_that_crosses_a_stop",
    "test_an_answer_that_nobody_waits_for_any_more_does_not_leave",
    "test_stop_ends_the_turn_and_the_work_there",
    "test_stop_while_the_message_is_on_its_way",
    "test_the_task_of_a_message_is_stored_although_the_database_fails",
    "worries",
]

OUTSIDE = canonicalize_origin("https://agent.example.net")
CARD_PATH = "/.well-known/agent-card.json"
CARD = {
    "name": "Timetable",
    "description": "Knows when trains go.",
    "version": "1",
    "supportedInterfaces": [
        {"url": f"{OUTSIDE}/a2a", "protocolBinding": "HTTP+JSON", "protocolVersion": "1.0"}
    ],
    "defaultInputModes": ["text/plain"],
}


class Outside(Elsewhere):
    """The same scripted agent, at an address of its own and without signed requests."""

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        super().install(monkeypatch)
        scripted = FederationHttpClient.request

        async def request(
            client: Any, origin: str, method: str, target: str, **options: Any
        ) -> FederationResponse:
            assert origin == OUTSIDE and options.get("subject") is None
            assert "Authorization" not in (options.get("headers") or {})
            if target == CARD_PATH:
                return FederationResponse(200, httpx.Headers(), json.dumps(CARD).encode())
            target = target.removesuffix("?historyLength=0")
            path = f"/a2a/v1/agents/gardener{target.removeprefix('/a2a')}"
            person = "@alice@a.example.org"
            return await scripted(client, THERE, method, path, subject=person, body=options["body"])

        monkeypatch.setattr(FederationHttpClient, "request", request)

    def ask(self, task_id: str, *_: Any, **__: Any) -> None:
        """Ask in plain words, because only an agent of Cognis has forms."""
        self.end(task_id, "Which day?", state="INPUT_REQUIRED")

    def answer_at_once(self, text: str) -> None:
        """Be an agent without tasks: the answer to a message is the answer, with its file."""
        file = {"raw": "MDg6MTI=", "filename": "times.txt", "mediaType": "text/plain"}
        message = {"messageId": "m", "role": "ROLE_AGENT", "parts": [{"text": text}, file]}
        self.refusal = (200, {"message": message})


class OutsideSetup(Setup):
    """Alice's instance and her chat with an external agent."""

    async def accept(self) -> None:
        one = self.here.one
        agents = one.app.state.external_agents
        url = f"{OUTSIDE}{CARD_PATH}"
        seen = await one.do(agents.preview(OWNER, url))
        added = await one.do(agents.add(OWNER, url, terms=seen.terms))
        chat = await one.do(one.app.state.accepted_agents.create_chat(OWNER, added.agent_id))
        self.chat = chat.conversation_id


@pytest.fixture
def setup(backend: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Setup]:
    there = Outside()
    there.install(monkeypatch)
    fast_takeover(monkeypatch)
    monkeypatch.setattr(remote_tasks, "_FIRST_CHECK", timedelta(seconds=0.2))
    monkeypatch.setattr(remote_tasks, "_LONGEST_CHECK", timedelta(seconds=1))
    monkeypatch.setattr(remote_tasks, "_LONGEST_EXTERNAL_CHECK", timedelta(seconds=1))
    monkeypatch.setenv("COGNIS_SHUTDOWN_DRAIN_TIMEOUT_SECONDS", "0.5")
    with instance(backend, tmp_path, monkeypatch) as here:
        setup = OutsideSetup(here, there)
        yield setup
        for gate in setup.gates:
            gate.opened.set()
        there.before = there.after = here.world.intaris.on_append = None


async def unknown(setup: Setup, sent: int) -> str:
    """The turn says that nobody knows, and nothing was repeated. Returns its ID."""
    turn = await setup.turn()
    code = ExternalReason.OUTCOME_UNKNOWN
    assert (turn.status, (await setup.reported())[-1]) == (
        "failed",
        (code.value, EXTERNAL_REASONS[code]),
    )
    await asyncio.sleep(1.5)
    assert len(setup.there.messages) == sent and await setup.answers() == []
    return turn.turn_id


@both_databases
@pytest.mark.parametrize("arrived", [False, True], ids=["before", "after"])
async def test_a_crash_while_the_message_is_sent_is_not_repeated(
    setup: Setup, arrived: bool
) -> None:
    await setup.accept()
    gate = setup.gate()

    async def hold(method: str, target: str) -> None:
        if target.endswith("message:send") and not gate.reached.is_set():
            await gate.wait()

    if arrived:
        setup.there.after = hold
    else:
        setup.there.before = hold
    await setup.send()
    await gate.until_reached()
    await setup.here.one.crash()
    await setup.here.take_over()
    turn_id = await unknown(setup, sent=int(arrived))
    # A person may try again. It is the same message, for an agent that recognizes it.
    await setup.send(is_retry=True, retry_source_turn_id=turn_id, by=setup.here.two)
    await setup.until(lambda row: row.state == "waiting")
    setup.there.end("task-1", "At noon.")
    await once(setup)
    assert len(setup.there.messages) == 1 + int(arrived)


@pytest.mark.parametrize("backend", ["sqlite"])
@pytest.mark.parametrize("goes_on", [True, False])
async def test_an_answer_that_the_agent_refuses(setup: Setup, goes_on: bool) -> None:
    """It can refuse one because it went on without it in the same moment."""
    await setup.accept()
    await setup.send()
    await setup.until(lambda row: row.state == "waiting")
    setup.there.end("task-1", "Which day?", state="INPUT_REQUIRED")
    await setup.until(lambda row: row.question_id is not None)
    setup.there.refusal = (400, {})

    async def end(method: str, target: str) -> None:
        if target.endswith("message:send") and goes_on:
            setup.there.end("task-1", "At noon.")

    setup.there.after = end
    await setup.reply("Sunday")
    turn = await setup.turn()
    if goes_on:
        assert (turn.status, (await setup.answers())[-1]) == ("completed", "At noon.")
    else:
        code = ExternalReason.OUTCOME_UNKNOWN
        assert (turn.status, (await setup.reported())[-1][0]) == ("failed", code)
    assert len(setup.there.messages) == 2


@both_databases
@pytest.mark.parametrize("arrived", [False, True], ids=["before", "after"])
async def test_a_crash_while_an_answer_is_sent_is_not_repeated(
    setup: Setup, arrived: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The agent asked something, and the controller that passes the answer on is gone."""
    monkeypatch.setattr(remote_tasks, "_ANSWER_LOOKS", 3)
    await setup.accept()
    await setup.send()
    await setup.until(lambda row: row.state == "waiting")
    setup.there.end("task-1", "Which day?", state="INPUT_REQUIRED")
    await setup.until(lambda row: row.question_id is not None)
    gate = setup.gate()

    async def hold(method: str, target: str) -> None:
        if target.endswith("message:send") and not gate.reached.is_set():
            await gate.wait()

    if arrived:
        setup.there.after = hold
    else:
        setup.there.before = hold
    await setup.reply("Sunday")
    await gate.until_reached()
    await setup.here.one.crash()
    await setup.here.take_over()
    if arrived:
        setup.there.end("task-1", "At noon.")
        turn = await setup.turn()
        assert (turn.status, (await setup.answers())[-1]) == ("completed", "At noon.")
    else:
        # The agent still asks. Nobody here can tell whether it heard the answer.
        turn = await setup.turn()
        code = ExternalReason.OUTCOME_UNKNOWN
        assert (turn.status, (await setup.reported())[-1][0]) == ("failed", code)
    await asyncio.sleep(1.5)
    assert len(setup.there.messages) == 1 + int(arrived)


@both_databases
async def test_a_lost_answer_ends_the_turn_and_a_failed_connection_does_not(setup: Setup) -> None:
    await setup.accept()
    refused = iter(range(2))

    async def refuse_connection(method: str, target: str) -> None:
        if target.endswith("message:send") and next(refused, None) is not None:
            raise FederationUnreachableError(unsent=True)

    setup.there.before = refuse_connection
    await setup.send()
    await setup.until(lambda row: row.state == "waiting")
    setup.there.end("task-1", "At noon.")
    await once(setup)
    assert next(refused, None) is None and len(setup.there.messages) == 1

    async def lose(method: str, target: str) -> None:
        if target.endswith("message:send"):
            raise FederationUnreachableError

    setup.there.after = lose
    await setup.send("And then?")
    turn = await setup.turn()
    assert (turn.status, (await setup.reported())[-1][0]) == (
        "failed",
        ExternalReason.OUTCOME_UNKNOWN,
    )
    await asyncio.sleep(1.5)
    assert len(setup.there.messages) == 2


@both_databases
async def test_a_known_task_is_asked_about_before_the_outcome_is_called_unknown(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    await setup.accept()
    monkeypatch.setattr(remote_tasks, "_SILENCE", timedelta(seconds=1))
    silent, looks = True, 0

    async def fall_silent(method: str, target: str) -> None:
        nonlocal looks
        if silent and method == "GET":
            looks += 1
            raise FederationUnreachableError

    setup.there.after = fall_silent
    await setup.send()
    turn_id = await unknown(setup, sent=1)
    assert looks > 1
    silent = False
    setup.there.end("task-1", "At noon.")
    # Trying again asks about the task that is there, and sends nothing.
    await setup.send(is_retry=True, retry_source_turn_id=turn_id)
    await once(setup)
    assert len(setup.there.messages) == 1


@both_databases
@pytest.mark.parametrize("stored", [False, True], ids=["before", "after"])
async def test_a_crash_with_an_answer_that_came_without_a_task(
    setup: Setup, stored: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nobody can ask for it again, so it is in the chat or the turn says that it is lost."""
    monkeypatch.setattr(remote_tasks, "_KEEP_SECONDS", 1.0)
    await setup.accept()
    there: Any = setup.there
    there.answer_at_once("At noon.")
    gate = setup.gate()

    async def hold(moment: str, events: list[dict[str, Any]]) -> None:
        written = moment == ("after" if stored else "before")
        if written and REMOTE_ANSWER_KEY in events[0]["data"] and not gate.reached.is_set():
            await gate.wait()

    setup.here.world.intaris.on_append = hold
    await setup.send()
    await gate.until_reached()
    await setup.here.one.crash()
    await setup.here.take_over()
    turn = await setup.turn()
    if stored:
        assert turn.status == "completed" and await setup.answers() == ["At noon."]
    else:
        assert (await setup.reported())[-1] == (Reason.LOST, EXTERNAL_REASONS[Reason.LOST])
        assert await setup.answers() == []
    assert len(there.messages) == 1
    [row] = await setup.here.two.rows(A2ARemoteTaskRow)
    assert row.state == ("completed" if stored else "failed")

    # The file stays with its answer. Without one, the cleanup of temporary files takes it.
    state = setup.here.two.app.state
    [file] = await setup.here.two.rows(ArtifactRecordRow)

    async def expired() -> list[str]:
        async with state.session_factory() as session:
            later = datetime.now(UTC) + timedelta(days=8)
            found = await list_expired_temporary_artifacts(session, now=later)
            return [one.artifact_id for one in found]

    left_over = await setup.here.two.do(expired())
    opened = await setup.here.two.do(state.remote_tasks.find_file(OWNER, f"{row.task_id}.f1"))
    if stored:
        assert (file.status, file.expires_at, left_over) == ("attached", None, [])
        content = await setup.here.two.do(
            attachments.read_answer_file(
                state.session_factory,
                state.artifact_store,
                answer_id=row.task_id,
                file_id="f1",
                owner_email=OWNER,
            )
        )
        assert opened is not None and content == b"08:12"
    else:
        assert (file.status, left_over, opened) == ("temporary", [file.artifact_id], None)


@both_databases
async def test_a_chat_that_is_deleted_before_an_answer_without_a_task(
    setup: Setup, worries: list[str]
) -> None:
    """Only the turn has this answer, and there is no place for it or its file any more."""
    await setup.accept()
    there: Any = setup.there
    there.answer_at_once("At noon.")
    gate = setup.gate()

    async def hold(method: str, target: str) -> None:
        if target.endswith("message:send"):
            await gate.wait()

    there.after = hold
    await setup.send()
    await gate.until_reached()
    await setup.close_chat()
    gate.opened.set()
    assert (await setup.turn()).status == "cancelled"
    assert (await setup.message()).state == "canceled"
    assert await setup.here.one.rows(ArtifactRecordRow) == []
    assert worries == [] and len(there.messages) == 1


@both_databases
async def test_an_answer_without_a_task_waits_for_the_database(
    setup: Setup, worries: list[str]
) -> None:
    """Nobody can ask for it again, and sending the message again could do the work twice."""
    await setup.accept()
    there: Any = setup.there
    there.answer_at_once("At noon.")
    answered, failures = False, iter(range(2))

    async def note(method: str, target: str) -> None:
        nonlocal answered
        answered = answered or target.endswith("message:send")

    def fail(_: Any, __: Any, statement: str, *___: Any) -> None:
        task = asyncio.current_task()
        sends = task is not None and task.get_name().startswith("a2a-send")
        if answered and sends and next(failures, None) is not None:
            raise OperationalError(statement, {}, Exception("the connection is lost"))

    there.after = note
    engine = setup.here.one.app.state.session_factory.kw["bind"].sync_engine
    event.listen(engine, "before_cursor_execute", fail)
    await setup.send()
    assert (await setup.turn()).status == "completed"
    assert await setup.answers() == ["At noon."]
    assert next(failures, None) is None and len(worries) == 2 and len(there.messages) == 1


def test_every_reason_reaches_the_person_as_it_is_written() -> None:
    """The scheduler shows the text of a code that it knows, and a general one otherwise."""
    for reason, text in EXTERNAL_REASONS.items():
        assert reason.value.startswith("remote_agent_")
        assert sanitize_client_error_detail(text, fallback="") == text


@pytest.mark.parametrize("backend", ["sqlite"])
async def test_what_ends_the_wait_does_not_say_that_the_work_was_not_done(setup: Setup) -> None:
    """The agent forgot a task, for example because it was started again."""
    await setup.accept()
    await setup.send()
    await setup.until(lambda row: row.state == "waiting")

    async def forget(method: str, target: str) -> None:
        del setup.there.tasks["task-1"]
        setup.there.before = None

    answer = setup.there._answer
    setup.there._answer = lambda method, target, body: (  # type: ignore[method-assign]
        answer(method, target, body) if method == "POST" else (404, {})
    )
    setup.there.before = forget
    await unknown(setup, sent=1)
