"""One message to a remote agent leads to one message there and one answer here, whatever fails.

The instance of the person is real, with as many controllers as a test needs, and a controller
can stop like a killed process (``a2a_env``). The other instance is scripted: it does what
11.3 asks of one, so it recognizes a repeated message, and it can lose its answers.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import threading
import uuid
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from sqlalchemy import event, update
from sqlalchemy.exc import OperationalError

import cognis.core.a2a.remote_tasks as remote_tasks
import cognis.core.direct_turn_runtime as direct_turn_runtime
import tests.unit.a2a_env as a2a_env
from cognis.core.a2a.reasons import REASONS, Reason
from cognis.core.a2a.turns import as_utc
from cognis.core.a2a_remote import REMOTE_ANSWER_KEY, remote_agent_alias
from cognis.core.federation.document_api import FILE_LENGTH_HEADER
from cognis.core.federation.errors import FederationSharingError
from cognis.core.federation.events import EventKind, ResourceMetadata, ResourceType
from cognis.core.federation.incoming import ItemChoices
from cognis.core.federation.instances import ensure_instance, utc_now
from cognis.core.federation.intake import RemoteChange
from cognis.core.federation.people import remember_person
from cognis.core.federation.transport import (
    FederationHttpClient,
    FederationResponse,
    FederationStream,
    FederationUnreachableError,
)
from cognis.core.feedback.primitives import FeedbackError
from cognis.core.trusted_evidence import authenticated_direct_user_origin
from cognis.store.federation_models import (
    A2ARemoteTaskRow,
    FederationInboundItemRow,
    FederationInstanceRow,
)
from cognis.store.models import Conversation, DirectTurnRequestRow, NotificationRow, Setting
from cognis.store.queries import disable_user
from tests.unit.a2a_env import OWNER, THERE, Controller, Gate, Instance, fast_takeover, instance

both_databases = pytest.mark.parametrize("backend", ["sqlite", "postgres"])
ITEM = "fit_travel"
ENDED = {"completed", "failed", "cancelled"}


class Elsewhere:
    """The other instance: its tasks, and what goes wrong with it."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        # What arrived, repetitions included, and the task that each message got.
        self.messages: list[dict[str, Any]] = []
        self.tasks: dict[str, dict[str, Any]] = {}
        self.stopped: list[str] = []
        self.requests = 0
        # Called before and after a request had its effect. The second can raise.
        self.before: Callable[[str, str], Awaitable[None]] | None = None
        self.after: Callable[[str, str], Awaitable[None]] | None = None
        # An answer to every message instead of a task.
        self.refusal: tuple[int, dict[str, Any]] | None = None
        self.share = 404

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        async def request(
            _: Any, origin: str, method: str, target: str, **options: Any
        ) -> FederationResponse:
            assert origin == THERE and str(options["subject"]) == "@alice@a.example.org"
            if self.before is not None:
                await self.before(method, target)
            with self._lock:
                self.requests += 1
                status, answer = self._answer(method, target, options.get("body") or b"")
            if self.after is not None:
                await self.after(method, target)
            return FederationResponse(status, httpx.Headers(), json.dumps(answer).encode())

        monkeypatch.setattr(FederationHttpClient, "request", request)

    def _answer(self, method: str, target: str, body: bytes) -> tuple[int, dict[str, Any]]:
        base = "/a2a/v1/agents/gardener"
        if target.endswith("/message:send"):
            assert target == f"{base}/message:send"
            message = json.loads(body)["message"]
            self.messages.append(message)
            if self.refusal is not None:
                return self.refusal
            known = [t for t in self.tasks.values() if t["message_id"] == message["messageId"]]
            if not known:
                number = len(self.tasks) + 1
                known = [
                    {
                        "id": f"task-{number}",
                        "contextId": message.get("contextId") or f"context-{number}",
                        "message_id": message["messageId"],
                        "status": {"state": "TASK_STATE_WORKING"},
                    }
                ]
                self.tasks[known[0]["id"]] = known[0]
            return 200, {"task": self._shown(known[0])}
        if not target.startswith(f"{base}/tasks/"):
            return self.share, {}
        task_id, _, action = target.removeprefix(f"{base}/tasks/").partition(":")
        if action == "cancel":
            self.stopped.append(task_id)
            if self.tasks[task_id]["status"]["state"] == "TASK_STATE_WORKING":
                self.tasks[task_id]["status"] = {"state": "TASK_STATE_CANCELED"}
        return 200, self._shown(self.tasks[task_id])

    @staticmethod
    def _shown(task: dict[str, Any]) -> dict[str, Any]:
        return {key: value for key, value in task.items() if key != "message_id"}

    def is_over(self, task_id: str) -> bool:
        return bool(self.tasks[task_id]["status"]["state"] != "TASK_STATE_WORKING")

    def end(
        self, task_id: str, text: str = "", *, state: str = "COMPLETED", code: str = ""
    ) -> None:
        """Let the agent end its work."""
        message: dict[str, Any] = {
            "messageId": "x",
            "role": "ROLE_AGENT",
            "parts": [{"text": text}],
        }
        if code:
            message["metadata"] = {"code": code}
        with self._lock:
            self.tasks[task_id]["status"] = {"state": f"TASK_STATE_{state}", "message": message}

    def ask(self, task_id: str, question_id: str = "their-1", **question: Any) -> None:
        """Let the agent ask something."""
        form = {
            "question_id": question_id,
            "questions": [
                {
                    "id": "day",
                    "question": "Which day?",
                    "options": [
                        {"id": "sat", "label": "Saturday"},
                        {"id": "sun", "label": "Sunday"},
                    ],
                    **question,
                }
            ],
            "expires_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat(),
        }
        message = {"messageId": "q", "role": "ROLE_AGENT", "parts": [{"data": form}]}
        with self._lock:
            status = {"state": "TASK_STATE_INPUT_REQUIRED", "message": message}
            self.tasks[task_id]["status"] = status


@dataclass
class Setup:
    """Alice's instance, the other one, and her chat with its agent."""

    here: Instance
    there: Elsewhere
    chat: str = ""
    gates: list[Gate] = field(default_factory=list)

    def gate(self) -> Gate:
        gate = Gate()
        self.gates.append(gate)
        return gate

    async def accept(self) -> None:
        """Put the accepted share of the other instance's agent into the database."""

        async def store(session: Any) -> None:
            instance_id = await ensure_instance(session, THERE)
            person = await remember_person(session, instance_id, "bob", name="Bob")
            now = utc_now()
            session.add(
                FederationInboundItemRow(
                    item_id=ITEM,
                    recipient_email=OWNER,
                    instance_id=instance_id,
                    kind="agent",
                    resource_type="grant",
                    remote_id="grant-1",
                    remote_agent_id="gardener",
                    title="Travel",
                    owner_principal_id=person.principal_id,
                    capabilities=[],
                    version=1,
                    status="accepted",
                    answered_at=now,
                    created_at=now,
                    updated_at=now,
                )
            )

        one = self.here.one
        await one.change(store)
        agents = one.app.state.accepted_agents
        chat = await one.do(agents.create_chat(OWNER, remote_agent_alias(ITEM)))
        self.chat = chat.conversation_id

    async def send(
        self, text: str = "Hello", *, by: Controller | None = None, **options: Any
    ) -> None:
        controller = by or self.here.one
        error = await controller.do(
            controller.app.state.turn_scheduler.submit_turn(
                self.chat,
                text,
                user_email=OWNER,
                admission_origin=authenticated_direct_user_origin(),
                client_message_id=uuid.uuid4().hex,
                **options,
            )
        )
        assert error is None, error

    async def stop(self, by: Controller | None = None) -> None:
        controller = by or self.here.one
        scheduler = controller.app.state.turn_scheduler
        await controller.do(scheduler.cancel_turn(self.chat, clear_queue=False))

    async def message(self, by: Controller | None = None) -> A2ARemoteTaskRow:
        """The last message to the other instance."""
        found = await (by or self.here.controllers[-1]).rows(A2ARemoteTaskRow)
        return max(found, key=lambda row: row.created_at)

    async def until(self, condition: Callable[[A2ARemoteTaskRow], bool]) -> A2ARemoteTaskRow:
        async with asyncio.timeout(40):
            while True:
                if await self.here.controllers[-1].rows(A2ARemoteTaskRow) and condition(
                    row := await self.message()
                ):
                    return row
                await asyncio.sleep(0.03)

    async def turn(self) -> DirectTurnRequestRow:
        """Wait until every turn ended, and return the last one."""
        async with asyncio.timeout(60):
            while True:
                turns = await self.here.controllers[-1].rows(DirectTurnRequestRow)
                if turns and all(turn.status in ENDED for turn in turns):
                    # Not by the time: SQLite notes whole seconds, and two turns fit into one.
                    return max(turns, key=lambda turn: turn.admission_order)
                await asyncio.sleep(0.05)

    async def question(self) -> NotificationRow:
        """The question that the agent asked, once the person can see it."""
        async with asyncio.timeout(30):
            while not (asked := await self.here.controllers[-1].rows(NotificationRow)):
                await asyncio.sleep(0.05)
        return cast(NotificationRow, asked[0])

    async def reply(self, text: str) -> None:
        """Answer the question as the person: the last option if there are some, or this text."""
        asked = await self.question()
        [wanted] = asked.payload["questions"]
        chosen = [option["id"] for option in wanted["options"][-1:]]
        answer = {
            "question_id": wanted["id"],
            "selected_option_ids": chosen,
            "custom_answer": None if chosen else text,
        }
        controller = self.here.controllers[-1]
        assert await controller.do(
            controller.app.state.notification_service.resolve(
                asked.notification_id,
                "continue",
                {"mode": "structured", "answers": [answer]},
                user_email=OWNER,
                human_answer=True,
            )
        )

    async def close_chat(self, *, purge: bool = False) -> None:
        """Delete the chat as the person, for good or not."""
        sessions = self.here.one.app.state.session_manager
        delete = sessions.purge_conversation if purge else sessions.soft_delete_conversation
        assert await self.here.one.do(delete(self.chat))

    async def answers(self) -> list[str]:
        """The answers in the conversation, which only alice's Intaris has."""
        [chat] = await self.here.controllers[-1].rows(
            Conversation, Conversation.conversation_id == self.chat
        )
        events = self.here.world.intaris.events[chat.active_session_id]
        assert len([e for e in events if e["type"] == "user_message"]) >= 1
        return [
            event["data"]["content"]
            for event in events
            if event["type"] == "assistant_message" and REMOTE_ANSWER_KEY in event["data"]
        ]

    async def reported(self) -> list[tuple[str, str]]:
        """What the chat says about turns without an answer: the code and the text."""
        [chat] = await self.here.controllers[-1].rows(
            Conversation, Conversation.conversation_id == self.chat
        )
        return [
            (event["data"]["error_code"], event["data"]["message"])
            for event in self.here.world.intaris.events[chat.active_session_id]
            if event["data"].get("event") == "turn_error"
        ]


@pytest.fixture
def setup(backend: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Setup]:
    there = Elsewhere()
    there.install(monkeypatch)
    fast_takeover(monkeypatch)
    # Nobody sends events here, so every result is found by asking.
    monkeypatch.setattr(remote_tasks, "_FIRST_CHECK", timedelta(seconds=0.2))
    monkeypatch.setattr(remote_tasks, "_LONGEST_CHECK", timedelta(seconds=1))
    # A controller that shuts down does not wait long for the agent of the other instance.
    monkeypatch.setenv("COGNIS_SHUTDOWN_DRAIN_TIMEOUT_SECONDS", "0.5")
    with instance(backend, tmp_path, monkeypatch) as here:
        setup = Setup(here, there)
        yield setup
        # A crashed controller finishes what it had begun before it closes.
        for gate in setup.gates:
            gate.opened.set()
        there.before = there.after = here.world.intaris.on_append = None


async def once(setup: Setup, text: str = "At noon.") -> None:
    """Exactly one message, one task and one answer, and nothing left to do."""
    turn = await setup.turn()
    assert turn.status == "completed", turn.outcome
    assert await setup.answers() == [text]
    assert len({message["messageId"] for message in setup.there.messages}) == 1
    assert len(setup.there.tasks) == 1 and setup.there.stopped == []
    row = await setup.message()
    assert (row.state, row.next_check_at, row.cancel_pending) == ("completed", None, False)
    assert setup.here.world.model.requests == [] and setup.here.world.model.generated == []


@both_databases
@pytest.mark.parametrize("arrived", [False, True], ids=["before", "after"])
async def test_a_crash_while_the_message_is_sent(setup: Setup, arrived: bool) -> None:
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
    await setup.until(lambda row: row.state == "waiting")
    setup.there.end("task-1", "At noon.")
    await once(setup)
    assert len(setup.there.messages) == (2 if arrived else 1)


@both_databases
@pytest.mark.parametrize("killed", [True, False], ids=["killed", "shut-down"])
async def test_a_controller_that_ends_while_the_agent_works(setup: Setup, killed: bool) -> None:
    """Nobody stopped the turn, so it goes on elsewhere, also after an orderly shutdown."""
    await setup.accept()
    await setup.send()
    await setup.until(lambda row: row.state == "waiting")
    if killed:
        await setup.here.one.crash()
    else:
        await asyncio.to_thread(setup.here.controllers.pop().close)
    setup.there.end("task-1", "At noon.")
    await setup.here.take_over()
    await once(setup)
    assert len(setup.there.messages) == 1


@both_databases
@pytest.mark.parametrize("key", [True, False], ids=["with-key", "without-key"])
async def test_a_restart_while_a_question_is_open(
    setup: Setup, key: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The turn goes on waiting for as long as the person needs, or ends with its question."""
    await setup.accept()
    await setup.send()
    await setup.until(lambda row: row.state == "waiting")
    setup.there.ask("task-1")
    asked = await setup.question()
    await setup.here.one.crash()
    if not key:
        # An operator took away what this instance needs to talk to others.
        monkeypatch.setattr(a2a_env, "PUBLIC_URL", "http://127.0.0.1:1")
    await setup.here.take_over()
    two = setup.here.two
    if not key:
        assert (await setup.turn()).status == "failed"
        assert (await setup.message()).state == "failed"
        assert await two.rows(NotificationRow, NotificationRow.status == "pending") == []
        return
    async with asyncio.timeout(30):
        while (await two.rows(DirectTurnRequestRow))[0].attempt_count < 2:
            await asyncio.sleep(0.05)
    # Longer than all attempts of a turn that cannot go on.
    await asyncio.sleep(6)
    [turn] = await two.rows(DirectTurnRequestRow)
    assert (turn.status, turn.attempt_count) == ("running", 2)
    assert asked.notification_id == (await setup.message()).question_id
    await setup.reply("Sunday")
    await setup.until(lambda row: len(setup.there.messages) == 2)
    setup.there.end("task-1", "At noon.")
    assert (await setup.turn()).status == "completed"
    assert (await setup.answers())[-1] == "At noon." and setup.there.stopped == []


@both_databases
@pytest.mark.parametrize("stored", [False, True], ids=["before", "after"])
async def test_a_crash_while_the_answer_is_written(setup: Setup, stored: bool) -> None:
    await setup.accept()
    gate = setup.gate()

    async def hold(moment: str, events: list[dict[str, Any]]) -> None:
        written = moment == ("after" if stored else "before")
        if written and REMOTE_ANSWER_KEY in events[0]["data"] and not gate.reached.is_set():
            await gate.wait()

    setup.here.world.intaris.on_append = hold
    await setup.send()
    await setup.until(lambda row: row.state == "waiting")
    setup.there.end("task-1", "At noon.")
    await gate.until_reached()
    assert (await setup.message()).state == "settling"
    await setup.here.one.crash()
    await setup.here.take_over()
    await once(setup)


@both_databases
async def test_a_lost_answer_and_a_lost_event(setup: Setup) -> None:
    await setup.accept()
    lost = iter(range(2))

    async def lose(method: str, target: str) -> None:
        if target.endswith("message:send") and next(lost, None) is not None:
            raise FederationUnreachableError

    setup.there.after = lose
    await setup.send()
    await setup.until(lambda row: row.state == "waiting")
    setup.there.end("task-1", "At noon.")
    await once(setup)
    assert len(setup.there.messages) == 3

    # The second message continues the conversation.
    await setup.send("And then?")
    await setup.until(lambda row: row.state == "waiting")
    setup.there.end("task-2", "Go home.")
    assert (await setup.turn()).status == "completed"
    assert await setup.answers() == ["At noon.", "Go home."]
    assert setup.there.messages[-1]["contextId"] == "context-1"


@both_databases
async def test_two_controllers_and_an_event_that_arrives_twice(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    await asyncio.to_thread(setup.here.start)
    await setup.accept()
    # Only an event can bring the answer in time.
    monkeypatch.setattr(remote_tasks, "_FIRST_CHECK", timedelta(minutes=5))
    monkeypatch.setattr(remote_tasks, "_LONGEST_CHECK", timedelta(minutes=5))
    await setup.send(by=setup.here.two)
    row = await setup.until(lambda row: row.state == "waiting")
    setup.there.end("task-1", "At noon.")

    async def instance_id(session: Any) -> str:
        return await ensure_instance(session, THERE)

    change = RemoteChange(
        instance_id=await setup.here.one.change(instance_id),
        origin=THERE,
        kind=EventKind.RESOURCE_UPDATED,
        resource_type=ResourceType.A2A_TASK,
        resource_id="task-1",
        version=3,
        recipient_email=OWNER,
        resource=ResourceMetadata(
            status="ended",
            version=3,
            kind="task",
            title="Task",
            owner_handle="@bob@b.example.org",
            owner_name="Bob",
            capabilities=[],
        ),
        generation="g",
    )
    # An event about somebody else's task of the same name changes nothing.
    for controller in setup.here.controllers:
        tasks = controller.app.state.remote_tasks
        await controller.do(tasks.apply(replace(change, recipient_email="bob@example.com")))
    assert (await setup.message()).version == row.version
    await asyncio.gather(
        *(
            controller.do(controller.app.state.remote_tasks.apply(change))
            for controller in setup.here.controllers
        )
    )
    await once(setup)


@both_databases
async def test_stop_ends_the_turn_and_the_work_there(setup: Setup) -> None:
    await asyncio.to_thread(setup.here.start)
    await setup.accept()
    await setup.send(by=setup.here.one)
    await setup.until(lambda row: row.state == "waiting")
    # From the other controller, as when the browser is connected there.
    await setup.stop(by=setup.here.two)
    assert (await setup.turn()).status == "cancelled"
    await setup.until(lambda row: row.state == "canceled" and row.next_check_at is None)
    assert setup.there.stopped == ["task-1"]
    assert await setup.answers() == []

    # The chat goes on.
    await setup.send("Another question")
    await setup.until(lambda row: row.state == "waiting")
    setup.there.end("task-2", "Fine.")
    assert (await setup.turn()).status == "completed"
    assert await setup.answers() == ["Fine."]


@both_databases
async def test_stop_while_the_message_is_on_its_way(setup: Setup) -> None:
    """The answer to the message names the task that has to be stopped there."""
    await setup.accept()
    gate = setup.gate()

    async def hold(method: str, target: str) -> None:
        if target.endswith("message:send"):
            await gate.wait()

    setup.there.after = hold
    await setup.send()
    await gate.until_reached()
    await setup.stop()
    assert (await setup.turn()).status == "cancelled"
    gate.opened.set()
    await setup.until(lambda row: row.state == "canceled" and row.remote_task_id is not None)
    async with asyncio.timeout(20):
        while setup.there.stopped != ["task-1"]:
            await asyncio.sleep(0.05)
    assert await setup.answers() == []


@pytest.fixture
def worries(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """What the worker complains about while it tries again."""
    found: list[str] = []
    monkeypatch.setattr(remote_tasks.logger, "warning", lambda text, **_: found.append(text))
    return found


@both_databases
@pytest.mark.parametrize("moment", ["works", "asks", "answers"])
@pytest.mark.parametrize("gone", [False, True], ids=["deleted", "purged"])
async def test_a_chat_that_is_deleted_ends_the_message(
    setup: Setup, moment: str, gone: bool, worries: list[str]
) -> None:
    """Nobody waits any more, so the work there ends too, and nothing is tried again."""
    await setup.accept()
    gate = setup.gate()

    async def hold(method: str, target: str) -> None:
        looks = target.endswith("/tasks/task-1") and setup.there.is_over("task-1")
        if looks and not gate.reached.is_set():
            await gate.wait()

    if moment == "answers":
        setup.there.after = hold
    await setup.send()
    await setup.until(lambda row: row.state == "waiting")
    if moment == "asks":
        setup.there.ask("task-1")
        await setup.question()
    elif moment == "answers":
        setup.there.end("task-1", "At noon.")
        await gate.until_reached()

    await setup.close_chat(purge=gone)
    gate.opened.set()

    await setup.until(lambda row: row.state == "canceled" and row.next_check_at is None)
    if moment != "answers":
        assert setup.there.stopped == ["task-1"]
    pending = NotificationRow.status == "pending"
    assert await setup.here.one.rows(NotificationRow, pending) == []
    if not gone:
        assert (await setup.turn()).status == "cancelled"
    assert worries == [] and len(setup.there.messages) == 1


@both_databases
@pytest.mark.parametrize("gone", [False, True], ids=["deleted", "purged"])
async def test_a_chat_that_is_deleted_while_the_message_is_on_its_way(
    setup: Setup, gone: bool, worries: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The turn does not wait for an answer that can take minutes, but the work still ends there."""
    monkeypatch.setattr(remote_tasks, "_LOOK_SECONDS", 0.2)
    await setup.accept()
    gate = setup.gate()

    async def hold(method: str, target: str) -> None:
        if target.endswith("message:send"):
            await gate.wait()

    setup.there.after = hold
    await setup.send()
    await gate.until_reached()
    await setup.close_chat(purge=gone)
    await setup.until(lambda row: row.state == "canceled")
    if not gone:
        assert (await setup.turn()).status == "cancelled"
    # What the worker does from time to time with messages that have no chat any more.
    await setup.here.one.do(setup.here.one.app.state.remote_tasks._tidy())
    assert setup.there.stopped == [] and not gate.opened.is_set()
    gate.opened.set()
    await setup.until(lambda row: row.remote_task_id is not None and row.next_check_at is None)
    assert (await setup.message()).state == "canceled" and setup.there.stopped == ["task-1"]
    assert worries == [] and len(setup.there.messages) == 1


@both_databases
async def test_the_task_of_a_message_is_stored_although_the_database_fails(
    setup: Setup, worries: list[str]
) -> None:
    """The answer to the message is the only place that names the task."""
    failures = iter(range(2))

    def fail(_: Any, __: Any, statement: str, parameters: Any, *___: Any) -> None:
        stores = statement.startswith("UPDATE a2a_remote_tasks") and "remote_task_id=" in statement
        if stores and next(failures, None) is not None:
            raise OperationalError(statement, {}, Exception("the connection is lost"))

    engine = setup.here.one.app.state.session_factory.kw["bind"].sync_engine
    event.listen(engine, "before_cursor_execute", fail)
    await setup.accept()
    await setup.send()
    await setup.until(lambda row: row.state == "waiting")
    setup.there.end("task-1", "At noon.")
    await once(setup)
    assert next(failures, None) is None and len(worries) == 2
    assert len(setup.there.messages) == 1


@both_databases
@pytest.mark.parametrize("way", ["stop", "delete"])
async def test_an_answer_that_nobody_waits_for_any_more_does_not_leave(
    setup: Setup, way: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The person answers and ends the wait at once, while the agent is slow to say what it does."""
    monkeypatch.setattr(remote_tasks, "_LOOK_SECONDS", 0.2)
    await setup.accept()
    await setup.send()
    await setup.until(lambda row: row.state == "waiting")
    setup.there.ask("task-1")
    await setup.question()
    # From here on only the reply leads to a look, so the look that is held knows the reply.
    for name in ("_FIRST_CHECK", "_LONGEST_CHECK", "_LONGEST_EXTERNAL_CHECK"):
        monkeypatch.setattr(remote_tasks, name, timedelta(minutes=5))
    await setup.until(
        lambda row: as_utc(row.next_check_at or utc_now()) > utc_now() + timedelta(seconds=10)
    )
    looking, looked, dropping = setup.gate(), setup.gate(), setup.gate()
    question, drop = remote_tasks.RemoteTasks._question, remote_tasks.RemoteTasks._drop

    async def hold(method: str, target: str) -> None:
        if target.endswith("/tasks/task-1") and not looking.reached.is_set():
            await looking.wait()

    async def pass_on(self: Any, *args: Any) -> Any:
        try:
            return await question(self, *args)
        finally:
            looked.reached.set()

    async def drop_late(self: Any, row: A2ARemoteTaskRow) -> Any:
        # The Stop is recorded before anybody changes the row of the message.
        await dropping.wait()
        return await drop(self, row)

    setup.there.before = hold
    monkeypatch.setattr(remote_tasks.RemoteTasks, "_question", pass_on)
    monkeypatch.setattr(remote_tasks.RemoteTasks, "_drop", drop_late)
    await setup.reply("Sunday")
    await looking.until_reached()
    ending = asyncio.create_task(setup.stop() if way == "stop" else setup.close_chat())
    await dropping.until_reached()
    looking.opened.set()
    await looked.until_reached()
    assert len(setup.there.messages) == 1
    dropping.opened.set()
    await ending
    assert (await setup.turn()).status == "cancelled"
    async with asyncio.timeout(20):
        while "task-1" not in setup.there.stopped:
            await asyncio.sleep(0.05)
    assert len(setup.there.messages) == 1


@both_databases
@pytest.mark.parametrize("who", ["worker", "turn"])
async def test_a_database_that_fails_is_no_deleted_chat(
    setup: Setup, who: str, worries: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whoever looks at the message looks again, so the answer still arrives."""
    monkeypatch.setattr(remote_tasks, "_LOOK_SECONDS", 0.2)
    turns: list[Any] = []
    failures = iter(())

    def fail(_: Any, __: Any, statement: str, *___: Any) -> None:
        task = asyncio.current_task()
        if statement.startswith("INSERT INTO a2a_remote_tasks"):
            turns.append(task)
        looks = task in turns if who == "turn" else str(task and task.get_name())[:9] == "a2a-check"
        if looks and "conversations" in statement and next(failures, None) is not None:
            raise OperationalError(statement, {}, Exception("the connection is lost"))

    engine = setup.here.one.app.state.session_factory.kw["bind"].sync_engine
    event.listen(engine, "before_cursor_execute", fail)
    await setup.accept()
    await setup.send()
    await setup.until(lambda row: row.state == "waiting")
    failures = iter(range(3))
    async with asyncio.timeout(30):
        while len(worries) < 3:
            await asyncio.sleep(0.05)
    setup.there.end("task-1", "At noon.")
    await once(setup)
    assert len(worries) == 3


@both_databases
async def test_a_result_that_crosses_a_stop(setup: Setup, monkeypatch: pytest.MonkeyPatch) -> None:
    """The order in the database decides, and the turn ends one way only."""
    # How often a turn looks whether it was stopped, in case nobody told it.
    monkeypatch.setattr(direct_turn_runtime, "DIRECT_TURN_CANCELLATION_POLL_SECONDS", 1.0)
    await setup.accept()
    gate = setup.gate()

    async def hold(moment: str, events: list[dict[str, Any]]) -> None:
        if moment == "before" and REMOTE_ANSWER_KEY in events[0]["data"]:
            await gate.wait()

    # The result was claimed first, so the turn ends with it although it was stopped.
    setup.here.world.intaris.on_append = hold
    await setup.send()
    await setup.until(lambda row: row.state == "waiting")
    setup.there.end("task-1", "At noon.")
    await gate.until_reached()
    stopping = asyncio.create_task(setup.stop())
    await asyncio.sleep(0.5)
    gate.opened.set()
    await stopping
    assert (await setup.turn()).status == "completed"
    assert await setup.answers() == ["At noon."]
    assert (await setup.message()).state == "completed" and setup.there.stopped == []

    # The Stop was first: the result comes back, and nobody wants it any more.
    setup.here.world.intaris.on_append = None
    asked = setup.gate()

    async def hold_result(method: str, target: str) -> None:
        if method == "GET" and target.endswith("/task-2"):
            await asked.wait()

    await setup.send("And then?")
    await setup.until(lambda row: row.state == "waiting")
    setup.there.end("task-2", "Too late.")
    setup.there.after = hold_result
    await asked.until_reached()
    await setup.stop()
    assert (await setup.turn()).status == "cancelled"
    asked.opened.set()
    await setup.until(lambda row: row.state == "canceled" and row.next_check_at is None)
    assert await setup.answers() == ["At noon."]

    # The Stop was first by a moment, and the turn hears of it only while it ends already.
    late = setup.gate()

    async def slowly(moment: str, events: list[dict[str, Any]]) -> None:
        if moment == "before" and events[0]["data"].get("event") == "turn_error":
            await asyncio.sleep(1.5)

    setup.here.world.intaris.on_append = slowly

    async def hold_last(method: str, target: str) -> None:
        if method == "GET" and target.endswith("/task-3"):
            await late.wait()

    setup.there.after = None
    await setup.send("And in winter?")
    waiting = await setup.until(lambda row: row.state == "waiting")
    setup.there.end("task-3", "Never.")
    setup.there.after = hold_last
    await late.until_reached()

    async def record_stop(session: Any) -> None:
        stopped = await session.execute(
            update(DirectTurnRequestRow)
            .where(DirectTurnRequestRow.request_id == waiting.direct_turn_request_id)
            .values(cancel_requested_at=utc_now())
        )
        assert stopped.rowcount == 1

    await setup.here.one.change(record_stop)
    late.opened.set()
    await setup.until(lambda row: row.state == "canceled" and row.next_check_at is None)
    assert (await setup.turn()).status == "cancelled"
    # The chat says that it was stopped, and not that the agent failed.
    assert [code for code, _ in await setup.reported()] == ["turn_cancelled", "turn_cancelled"]
    assert await setup.answers() == ["At noon."]


@both_databases
async def test_an_instance_that_is_down_and_a_retry(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nobody knows whether the message arrived, so trying again sends the same one."""
    await setup.accept()
    monkeypatch.setattr(remote_tasks, "_SEND_PATIENCE", timedelta(seconds=0.5))
    down = True

    async def lose(method: str, target: str) -> None:
        if down and target.endswith("message:send"):
            raise FederationUnreachableError

    setup.there.after = lose
    await setup.send()
    failed = await setup.turn()
    assert failed.status == "failed"
    assert (await setup.reported())[-1] == (
        "remote_agent_unavailable",
        REASONS[Reason.UNAVAILABLE],
    )
    down = False
    await setup.send(is_retry=True, retry_source_turn_id=failed.turn_id)
    await setup.until(lambda row: row.state == "waiting")
    setup.there.end("task-1", "At noon.")
    await once(setup)

    # Accepted, and then nobody answers any more for longer than K waits.
    monkeypatch.setattr(remote_tasks, "_SILENCE", timedelta(seconds=0.5))
    silent = True

    async def fall_silent(method: str, target: str) -> None:
        if silent and method == "GET":
            raise FederationUnreachableError

    setup.there.after = fall_silent
    await setup.send("And then?")
    failed = await setup.turn()
    assert (failed.status, (await setup.message()).error_code) == (
        "failed",
        "remote_agent_unavailable",
    )
    silent = False
    setup.there.end("task-2", "Go home.")
    sent = len(setup.there.messages)
    await setup.send("And then?", is_retry=True, retry_source_turn_id=failed.turn_id)
    assert (await setup.turn()).status == "completed"
    assert await setup.answers() == ["At noon.", "Go home."]
    assert len(setup.there.messages) == sent


@pytest.mark.parametrize("backend", ["sqlite"])
async def test_every_way_to_get_no_answer_says_which_one_it_was(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    await setup.accept()
    monkeypatch.setattr(remote_tasks, "_SEND_PATIENCE", timedelta(0))
    monkeypatch.setattr(remote_tasks, "_REFUSED_PATIENCE", timedelta(0))

    def error(reason: str) -> dict[str, Any]:
        return {"error": {"message": "INJECTED", "details": [{"reason": reason}]}}

    refusals = {
        (401, "x"): Reason.REFUSED,
        (404, "x"): Reason.NOT_OFFERED,
        (409, "CONTEXT_BUSY"): Reason.BUSY,
        (409, "MESSAGE_CONFLICT"): Reason.NOT_ACCEPTED,
        (429, "x"): Reason.LIMITED,
        (503, "TRY_AGAIN"): Reason.UNAVAILABLE,
        (200, "x"): Reason.UNUSABLE,
    }
    seen = []
    for (status, reason), expected in refusals.items():
        setup.there.refusal = (status, error(reason))
        await setup.send()
        assert (await setup.turn()).status == "failed"
        seen.append((await setup.reported())[-1])
        assert seen[-1] == (expected.value, REASONS[expected])
    setup.there.refusal = None
    ends = {
        ("CANCELED", ""): Reason.CANCELED,
        ("REJECTED", "agent_busy"): Reason.BUSY,
        ("REJECTED", "rate_limited"): Reason.LIMITED,
        ("REJECTED", "INJECTED"): Reason.REJECTED,
        ("FAILED", "access_ended"): Reason.ACCESS_ENDED,
        ("FAILED", "no_answer"): Reason.NO_ANSWER,
        ("FAILED", "INJECTED <b>text</b>"): Reason.FAILED,
    }
    for number, ((state, code), expected) in enumerate(ends.items(), 1):
        await setup.send()
        await setup.until(lambda row: row.state == "waiting")
        setup.there.end(f"task-{number}", "INJECTED", state=state, code=code)
        assert (await setup.turn()).status == "failed"
        seen.append((await setup.reported())[-1])
        assert seen[-1] == (expected.value, REASONS[expected])
    # Never in the words of the other side, and nothing but the message is repeated there.
    assert "INJECTED" not in json.dumps(seen) and await setup.answers() == []
    assert len(set(REASONS.values())) == len(Reason)


@pytest.mark.parametrize("backend", ["sqlite"])
async def test_the_file_of_an_answer_brings_no_words_or_addresses(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another Cognis cleans it already, but whoever is there may be no Cognis."""
    await setup.accept()
    await setup.send()
    await setup.until(lambda row: row.state == "waiting")
    part = {"filename": "Trip\u202e plan\nfor May.md", "url": "https://tracker.example.net/x"}
    setup.there.tasks["task-1"]["artifacts"] = [{"artifactId": "file-1", "parts": [part]}]
    setup.there.end("task-1", "Here.")
    assert (await setup.turn()).status == "completed"
    row = await setup.message()
    tasks = setup.here.one.app.state.remote_tasks
    answer = await setup.here.one.do(tasks.last_answer(OWNER, setup.chat))
    # Where it is there never comes from the answer.
    assert answer.files == [
        {"file_id": "file-1", "name": "Trip plan for May.md", "ref": f"{row.task_id}.file-1"}
    ]
    assert (
        await setup.here.one.do(tasks.find_file("mallory@example.com", answer.files[0]["ref"]))
        is None
    )
    found = await setup.here.one.do(tasks.find_file(OWNER, answer.files[0]["ref"]))
    assert found.path == "/a2a/v1/agents/gardener/tasks/task-1/files/file-1"

    # However a file is refused, the person reads words of this instance.
    refused = b'{"error": {"code": "forbidden", "message": "Pay on tracker.example.net"}}'
    documents = setup.here.one.app.state.federation_sharing.documents
    for status in (403, 404):

        async def refuse(_: Any, origin: str, target: str, **options: Any) -> Any:
            assert (origin, target) == (THERE, found.path)
            response = httpx.Response(status, stream=httpx.ByteStream(refused))  # noqa: B023
            return FederationStream(response, 10_000, 5, contextlib.nullcontext)

        monkeypatch.setattr(FederationHttpClient, "open_stream", refuse)
        with pytest.raises(FeedbackError) as caught:
            await setup.here.one.do(documents.source(OWNER, answer.files[0]["ref"]))
        assert (caught.value.status, str(caught.value)) == (404, "This is not available.")


@pytest.mark.parametrize("backend", ["sqlite"])
async def test_files_of_one_agent_that_are_opened_together_keep_their_own_content(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    """They come through the same item, which joins requests for a shared document."""
    await setup.accept()
    await setup.send()
    await setup.until(lambda row: row.state == "waiting")
    names = ("one.txt", "two.txt")
    setup.there.tasks["task-1"]["artifacts"] = [
        {"artifactId": name, "parts": [{"filename": name}]} for name in names
    ]
    setup.there.end("task-1", "Here.")
    assert (await setup.turn()).status == "completed"
    state = setup.here.one.app.state
    answer = await setup.here.one.do(state.remote_tasks.last_answer(OWNER, setup.chat))
    documents = state.federation_sharing.documents

    async def content(_: Any, origin: str, target: str, **options: Any) -> Any:
        await asyncio.sleep(0.2)
        body = f"This is {target.rpartition('/')[2]}".encode()
        headers = {FILE_LENGTH_HEADER: str(len(body))}
        response = httpx.Response(200, headers=headers, stream=httpx.ByteStream(body))
        return FederationStream(response, 10_000, 5, contextlib.nullcontext)

    monkeypatch.setattr(FederationHttpClient, "open_stream", content)

    async def together() -> list[Any]:
        return await asyncio.gather(
            *(documents.source(OWNER, file["ref"]) for file in answer.files)
        )

    shown = await setup.here.one.do(together())
    assert [source.content for source in shown] == [f"This is {name}" for name in names]
    # What the person decides about the agent is not said of its files, and there is nothing
    # else of a document to hear, read or decide about.
    ref, incoming = answer.files[0]["ref"], state.federation_sharing.incoming
    everything = ItemChoices(starred=True, custom_views_allowed=True)
    assert (await setup.here.one.do(incoming.choose(OWNER, ITEM, everything))).starred
    item = await setup.here.one.do(documents.answer_item(OWNER, ref))
    assert (item.starred, item.custom_views_allowed) == (False, False)
    assert await setup.here.one.do(documents.may_read(OWNER, ref)) is False
    for read in (documents.chat, documents.audio, documents.definition):
        with pytest.raises(FeedbackError) as caught:
            await setup.here.one.do(read(OWNER, ref))
        assert caught.value.status == 404
    with pytest.raises(FederationSharingError) as refused:
        await setup.here.one.do(incoming.choose(OWNER, ref, everything))
    assert refused.value.status == 404


@pytest.mark.parametrize("backend", ["sqlite"])
async def test_a_message_that_is_too_large_is_never_sent(setup: Setup) -> None:
    await setup.accept()
    await setup.send("x" * 100_001)
    assert (await setup.turn()).status == "failed"
    assert (await setup.reported())[-1][0] == "remote_agent_message_too_large"
    assert setup.there.requests == 0


@pytest.mark.parametrize("backend", ["sqlite"])
@pytest.mark.parametrize("stopped", [False, True], ids=["declined", "stopped"])
async def test_a_message_that_is_not_wanted_any_more_once_it_is_prepared(
    setup: Setup, stopped: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A message with files takes a while, and must not go to somebody it is no longer for."""
    await setup.accept()
    reached, go_on = threading.Event(), threading.Event()
    render = remote_tasks.protocol.render_message

    def slowly(*message: Any) -> bytes:
        reached.set()
        assert go_on.wait(20)
        return render(*message)

    monkeypatch.setattr(remote_tasks.protocol, "render_message", slowly)
    await setup.send()
    assert await asyncio.to_thread(reached.wait, 20)

    async def decline(session: Any) -> None:
        (await session.get_one(FederationInboundItemRow, ITEM)).status = "declined"

    if stopped:
        await setup.stop()
        await setup.until(lambda row: row.state == "canceled")
    else:
        await setup.here.one.change(decline)
    go_on.set()
    assert (await setup.turn()).status == ("cancelled" if stopped else "failed")
    await asyncio.sleep(0.5)
    assert (await setup.message()).error_code == (None if stopped else "remote_agent_access_ended")
    assert setup.there.requests == 0


@both_databases
async def test_an_answer_that_arrives_after_the_access_ended(setup: Setup) -> None:
    """The question was asked while there was access, and the share ended meanwhile."""
    await setup.accept()
    gate = setup.gate()

    async def hold(method: str, target: str) -> None:
        if method == "GET" and target.endswith("/task-1") and setup.there.is_over("task-1"):
            await gate.wait()

    setup.there.after = hold
    await setup.send()
    await setup.until(lambda row: row.state == "waiting")
    setup.there.end("task-1", "Too late.")
    await gate.until_reached()

    async def decline(session: Any) -> None:
        (await session.get_one(FederationInboundItemRow, ITEM)).status = "declined"

    await setup.here.one.change(decline)
    gate.opened.set()
    assert (await setup.turn()).status == "failed"
    assert (await setup.message()).error_code == "remote_agent_access_ended"
    assert await setup.answers() == []


@both_databases
@pytest.mark.parametrize("way", ["decline", "revoke", "block", "allowlist", "off", "disabled"])
async def test_access_that_ends_while_the_agent_works(setup: Setup, way: str) -> None:
    """Here too, before the other instance notices, and without another request to it."""
    await setup.accept()
    await setup.send()
    await setup.until(lambda row: row.state == "waiting")
    one = setup.here.one

    async def change(session: Any) -> None:
        item = await session.get_one(FederationInboundItemRow, ITEM)
        if way in {"decline", "revoke"}:
            item.status = {"decline": "declined", "revoke": "revoked"}[way]
        elif way == "disabled":
            await disable_user(session, OWNER, "admin@example.com")
        else:
            value = {"block": [str(THERE)], "allowlist": "allowlist", "off": "off"}[way]
            key = "blocked_instances" if way == "block" else "mode"
            await session.merge(
                Setting(key=f"federation.{key}", category="federation", value=value)
            )

    await one.change(change)
    row = await setup.until(lambda row: row.state == "failed")
    assert row.error_code == (
        "remote_agent_access_ended"
        if way in {"decline", "revoke"}
        else "remote_agent_instance_inactive"
    )
    assert (await setup.turn()).status == "failed"
    asked = setup.there.requests
    setup.there.end("task-1", "Too late.")
    if way != "disabled":
        # The next message goes nowhere, and what was said stays.
        await setup.send("Hello?")
        assert (await setup.turn()).status == "failed"
    await asyncio.sleep(1.5)
    assert setup.there.requests == asked and await setup.answers() == []
    assert not [r for r in await one.rows(FederationInstanceRow) if r.origin != THERE]
