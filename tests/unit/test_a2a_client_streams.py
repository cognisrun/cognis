"""What this side shows of a remote agent, and what it asks here, whatever fails (11.4).

The instance of the person is real, with controllers that can stop like a killed process. The
other one is scripted, as in ``test_a2a_client_crashes``, and offers streams.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable, Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import update

from cognis.core.a2a import remote_streams, remote_tasks
from cognis.core.a2a.messages import (
    DRAFT_ARTIFACT_ID,
    DRAFT_EXTENSION,
    DraftUpdate,
    RemoteTask,
    TaskState,
)
from cognis.core.a2a.remote_streams import FollowedTask, RemoteStreams
from cognis.core.a2a_remote import RemoteActivity, RemoteView
from cognis.core.federation.streams import StreamLimits
from cognis.core.federation.transport import (
    FederationHttpClient,
    FederationResponse,
    FederationUnreachableError,
)
from cognis.providers.a2a import client as protocol
from cognis.providers.a2a import server
from cognis.store.direct_turns import conversation_lease_key
from cognis.store.models import CoordinationLeaseRow, NotificationRow
from tests.unit.a2a_env import OWNER, THERE, Controller, fast_takeover, instance
from tests.unit.test_a2a_client_crashes import ITEM, Elsewhere, Setup

both_databases = pytest.mark.parametrize("backend", ["sqlite", "postgres"])
CARD = {
    "name": "Travel",
    "description": "x",
    "version": "1",
    "capabilities": {"streaming": True},
    "skills": [],
}


class Stream:
    """An answer of the other instance that stays open: its own view of one task."""

    def __init__(self, there: StreamingElsewhere, task_id: str) -> None:
        self.status = 200
        self.headers = httpx.Headers()
        self.closed = False
        self.broken = False
        self._there = there
        self._task_id = task_id
        self._told: Any = None
        self._text: str | None = None

    async def read(self) -> bytes:
        while True:
            if self.broken:
                raise FederationUnreachableError
            task = self._there.current(self._task_id)
            shown = json.dumps(task["status"], sort_keys=True)
            text = self._there.texts.get(self._task_id, "")
            if self._told is None:
                self._told = shown
                return self._event({"task": Elsewhere._shown(task)})
            if text != self._text:
                before, self._text = self._text, text
                appends = bool(before) and text.startswith(before or "")
                artifact = {
                    "artifactId": DRAFT_ARTIFACT_ID,
                    "extensions": [DRAFT_EXTENSION],
                    "parts": [{"text": text.removeprefix(before or "") if appends else text}],
                }
                return self._event(
                    {"artifactUpdate": {**self._ids(task), "artifact": artifact, "append": appends}}
                )
            if shown != self._told:
                self._told = shown
                return self._event({"statusUpdate": {**self._ids(task), "status": task["status"]}})
            await asyncio.sleep(0.02)

    @staticmethod
    def _ids(task: dict[str, Any]) -> dict[str, str]:
        return {"taskId": task["id"], "contextId": task["contextId"]}

    @staticmethod
    def _event(event: dict[str, Any]) -> bytes:
        return b"data: " + json.dumps(event).encode() + b"\n\n"

    async def aclose(self) -> None:
        self.closed = True


class StreamingElsewhere(Elsewhere):
    """The other instance, which streams and can ask questions."""

    def __init__(self) -> None:
        super().__init__()
        self.texts: dict[str, str] = {}
        self.streams: list[Stream] = []
        self.answers: list[dict[str, Any]] = []
        self.on_answer: Callable[[], Awaitable[None]] | None = None
        self.refuses_streams = False

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        super().install(monkeypatch)
        request = FederationHttpClient.request

        async def answered(client: Any, origin: str, method: str, target: str, **more: Any) -> Any:
            if target.endswith("/agent-card.json"):
                return FederationResponse(200, httpx.Headers(), json.dumps(CARD).encode())
            message = json.loads(more.get("body") or b"{}").get("message", {})
            if target.endswith("/message:send") and "taskId" in message:
                with self._lock:
                    self.answers.append(message)
                    task = self.tasks[message["taskId"]]
                    task["status"] = {"state": "TASK_STATE_WORKING"}
                    body = json.dumps({"task": self._shown(task)}).encode()
                if self.on_answer is not None:
                    await self.on_answer()
                return FederationResponse(200, httpx.Headers(), body)
            return await request(client, origin, method, target, **more)

        async def open_events(client: Any, origin: str, target: str, **more: Any) -> Any:
            assert origin == THERE and str(more["subject"]) == "@alice@a.example.org"
            assert more["headers"]["A2A-Version"] == "1.0"
            if self.refuses_streams:
                raise FederationUnreachableError
            task_id = target.rpartition("/")[2].removesuffix(":subscribe")
            stream = Stream(self, task_id)
            self.streams.append(stream)
            return stream

        monkeypatch.setattr(FederationHttpClient, "request", answered)
        monkeypatch.setattr(FederationHttpClient, "open_events", open_events)

    def current(self, task_id: str) -> dict[str, Any]:
        with self._lock:
            return dict(self.tasks[task_id])


@pytest.fixture
def setup(backend: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Setup]:
    there = StreamingElsewhere()
    there.install(monkeypatch)
    fast_takeover(monkeypatch)
    monkeypatch.setattr(remote_tasks, "_FIRST_CHECK", timedelta(seconds=0.2))
    monkeypatch.setattr(remote_tasks, "_LONGEST_CHECK", timedelta(seconds=1))
    monkeypatch.setenv("COGNIS_SHUTDOWN_DRAIN_TIMEOUT_SECONDS", "0.5")
    with instance(backend, tmp_path, monkeypatch) as here:
        yield Setup(here, there)


async def shown(setup: Setup, controller: Controller) -> str:
    """The text that the chat shows while the turn runs."""
    scheduler = controller.app.state.turn_scheduler
    streams = await controller.do(scheduler.active_stream_snapshots(setup.chat))
    return "".join(stream["content"] for stream in streams)


async def shows(setup: Setup, controller: Controller, text: str) -> None:
    async with asyncio.timeout(30):
        while await shown(setup, controller) != text:
            await asyncio.sleep(0.03)


async def question(setup: Setup) -> NotificationRow:
    async with asyncio.timeout(30):
        while not (found := await setup.here.controllers[-1].rows(NotificationRow)):
            await asyncio.sleep(0.03)
    [asked] = found
    return asked


async def reply(controller: Controller, asked: NotificationRow, option: str) -> bool:
    answers = [{"question_id": "q1", "selected_option_ids": [option]}]
    return bool(
        await controller.do(
            controller.app.state.notification_service.resolve(
                asked.notification_id,
                "continue",
                {"mode": "structured", "answers": answers},
                user_email=OWNER,
                human_answer=True,
            )
        )
    )


@pytest.mark.parametrize("killed", [True, False], ids=["killed", "shut down"])
@both_databases
async def test_a_turn_that_goes_on_elsewhere_shows_the_whole_text_again(
    setup: Setup, killed: bool
) -> None:
    there: Any = setup.there
    await setup.accept()
    await setup.send()
    await setup.until(lambda row: row.state == "waiting")
    there.texts["task-1"] = "Ferns grow"
    await shows(setup, setup.here.one, "Ferns grow")
    if killed:
        await setup.here.one.crash()
    else:
        await asyncio.to_thread(setup.here.controllers.pop().close)
    there.texts["task-1"] = "Ferns grow in the shade"
    await setup.here.take_over()
    await shows(setup, setup.here.controllers[-1], "Ferns grow in the shade")
    there.end("task-1", "Ferns grow in the shade.")
    assert (await setup.turn()).status == "completed"
    # The shown text was never stored, neither by the lost controller nor by the other one.
    assert await setup.answers() == ["Ferns grow in the shade."]
    assert "Ferns grow'" not in repr(setup.here.world.intaris.events)
    assert len(there.messages) == 1


@pytest.mark.parametrize("backend", ["sqlite"])
async def test_text_that_is_only_repeated_keeps_its_time(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The page says how old a message is, and would count into the future otherwise."""
    monkeypatch.setattr(remote_streams, "_REPEAT_SECONDS", 0.2)
    there: Any = setup.there
    one = setup.here.one
    await setup.accept()
    await setup.send()
    await setup.until(lambda row: row.state == "waiting")
    there.texts["task-1"] = "Ferns grow"
    await shows(setup, one, "Ferns grow")
    snapshots = one.app.state.turn_scheduler.active_stream_snapshots
    [first] = await one.do(snapshots(setup.chat))
    async with asyncio.timeout(20):
        repeated = first["chunk_count"] + 3
        while (last := (await one.do(snapshots(setup.chat)))[0])["chunk_count"] < repeated:
            await asyncio.sleep(0.05)
    assert last["updated_at"] == first["updated_at"]
    there.texts["task-1"] = "Ferns grow in the shade"
    await shows(setup, one, "Ferns grow in the shade")
    [newer] = await one.do(snapshots(setup.chat))
    assert newer["updated_at"] > last["updated_at"]


@both_databases
async def test_a_controller_that_lost_the_turn_does_not_go_on_showing_its_text(
    setup: Setup,
) -> None:
    there: Any = setup.there
    one = setup.here.one
    await setup.accept()
    await setup.send()
    await setup.until(lambda row: row.state == "waiting")
    # As for a browser that is connected to it.
    scheduler, pages = one.app.state.turn_scheduler, one.app.state.ws_manager
    scheduler.add_observer(setup.chat, pages._observer)
    there.texts["task-1"] = "Let me look first."
    await shows(setup, one, "Let me look first.")
    async with asyncio.timeout(20):
        while "Let me look first." not in repr(pages._relay_runtime_items):
            await asyncio.sleep(0.05)
    # Another controller has the turn now. This one lives on, and may not say how it ended.
    lease = update(CoordinationLeaseRow).where(
        CoordinationLeaseRow.resource_key == conversation_lease_key(setup.chat)
    )
    taken = lease.values(owner_id="another", fencing_token=CoordinationLeaseRow.fencing_token + 1)
    await one.change(lambda s: s.execute(taken))
    async with asyncio.timeout(40):
        while scheduler.has_running_turn(setup.chat):
            await asyncio.sleep(0.05)
    assert await shown(setup, one) == ""
    assert "Let me look first." not in repr(pages._relay_runtime_items)


@both_databases
async def test_a_stop_stores_nothing_that_can_have_been_taken_back(setup: Setup) -> None:
    there: Any = setup.there
    await setup.accept()
    await setup.send()
    await setup.until(lambda row: row.state == "waiting")
    there.texts["task-1"] = "Let me look first."
    await shows(setup, setup.here.one, "Let me look first.")
    # They take it back at the moment of the Stop. Nobody here can know that.
    await setup.stop()
    assert (await setup.turn()).status == "cancelled"
    assert await setup.answers() == []
    assert await shown(setup, setup.here.one) == ""


@both_databases
async def test_text_that_nobody_confirms_leaves_the_page(setup: Setup) -> None:
    there: Any = setup.there
    await setup.accept()
    await setup.send()
    await setup.until(lambda row: row.state == "waiting")
    there.texts["task-1"] = "Let me look first."
    await shows(setup, setup.here.one, "Let me look first.")
    # The connection breaks, and they take the text back. Nobody here hears that.
    there.refuses_streams = True
    for stream in there.streams:
        stream.broken = True
    await shows(setup, setup.here.one, "")
    assert (await setup.message()).state == "waiting"
    # When they are back, so is what they write then.
    there.texts["task-1"] = "Ferns grow"
    there.refuses_streams = False
    await shows(setup, setup.here.one, "Ferns grow")
    there.end("task-1", "Ferns grow.")
    assert (await setup.turn()).status == "completed"
    assert await setup.answers() == ["Ferns grow."]


@both_databases
async def test_a_stop_that_beats_the_result_takes_the_question_back(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    there: Any = setup.there
    await setup.accept()
    await setup.send()
    await setup.until(lambda row: row.state == "waiting")
    there.ask("task-1")
    asked = await question(setup)
    wanted = remote_tasks._wanted

    async def stopped_right_before_the_claim(session: Any, row: Any, *, lock: bool = False) -> bool:
        return False if lock else await wanted(session, row)

    monkeypatch.setattr(remote_tasks, "_wanted", stopped_right_before_the_claim)
    there.end("task-1", "I decided myself.")
    assert (await setup.turn()).status == "cancelled"
    assert "I decided myself." not in await setup.answers()
    async with asyncio.timeout(20):
        while True:
            [row] = await setup.here.one.rows(NotificationRow)
            if row.status == "resolved":
                break
            await asyncio.sleep(0.05)
    assert row.notification_id == asked.notification_id


@both_databases
async def test_a_question_outlives_a_crash_and_its_answer_is_sent_until_it_arrives(
    setup: Setup,
) -> None:
    there: Any = setup.there
    await setup.accept()
    await setup.send()
    await setup.until(lambda row: row.state == "waiting")
    there.ask("task-1")
    asked = await question(setup)
    await setup.here.one.crash()
    await setup.here.take_over()
    lost = iter(range(2))

    async def lose() -> None:
        if next(lost, None) is not None:
            # It arrived, and they ask on because nobody here knows that.
            there.ask("task-1")
            raise FederationUnreachableError

    there.on_answer = lose
    two = setup.here.controllers[-1]
    assert await reply(two, asked, "o2")
    await setup.until(lambda row: row.question_id is None and len(there.answers) == 3)
    first = there.answers[0]
    assert there.answers == [first] * 3
    assert first["parts"][0]["data"] == {
        "question_id": "their-1",
        "answers": [{"question_id": "day", "selected_option_ids": ["sun"], "custom_answer": None}],
    }
    there.end("task-1", "Sunday.")
    assert (await setup.turn()).status == "completed"
    # The question is in the chat once as well, as every question is.
    asked_, answer = await setup.answers()
    assert "Which day?" in asked_ and answer == "Sunday."
    [only] = await two.rows(NotificationRow)
    assert only.status == "resolved" and len(there.messages) == 1


@both_databases
async def test_a_question_ends_with_the_work(setup: Setup) -> None:
    """Whoever ends it: a Stop here, the end of the share, or the other side."""
    there: Any = setup.there
    await setup.accept()

    async def closed() -> bool:
        rows = await setup.here.one.rows(NotificationRow)
        return all(row.status == "resolved" for row in rows)

    async def ends(expected: str) -> None:
        assert (await setup.turn()).status == expected
        async with asyncio.timeout(20):
            while not await closed():
                await asyncio.sleep(0.05)

    async def begin(number: int) -> None:
        await setup.send(f"Question {number}")
        await setup.until(lambda row: row.state == "waiting" and row.remote_task_id is not None)
        there.ask(f"task-{number}", f"their-{number}")
        await setup.until(lambda row: row.question_id is not None)
        async with asyncio.timeout(20):
            while await closed():
                await asyncio.sleep(0.05)

    await begin(1)
    await setup.stop()
    await ends("cancelled")
    await begin(2)
    there.end("task-2", "I decided myself.")
    await ends("completed")
    await begin(3)
    incoming = setup.here.one.app.state.federation_sharing.incoming
    await setup.here.one.do(incoming.decline(OWNER, ITEM))
    await ends("failed")
    assert there.answers == [] and there.stopped == ["task-1"]
    # The stream is closed as well, within the time of one look.
    async with asyncio.timeout(10):
        while not all(stream.closed for stream in there.streams):
            await asyncio.sleep(0.05)


@pytest.mark.parametrize("backend", ["sqlite"])
@pytest.mark.parametrize(
    "bad",
    [
        {"question": "Which? " + "x" * 40_000},
        {"options": [{"id": str(n), "label": "x"} for n in range(51)]},
        {"question": "[x](javascript:alert(1))\u0000"},
        {"question": 7, "options": "sat"},
    ],
    ids=["long", "many options", "NUL", "other types"],
)
async def test_a_question_that_nobody_can_answer_ends_the_work(
    setup: Setup, bad: dict[str, Any]
) -> None:
    there: Any = setup.there
    await setup.accept()
    await setup.send()
    await setup.until(lambda row: row.state == "waiting")
    there.ask("task-1", **bad)
    assert (await setup.turn()).status == "failed"
    assert [code for code, _ in await setup.reported()] == ["remote_agent_unusable_answer"]
    assert await setup.here.one.rows(NotificationRow) == []
    async with asyncio.timeout(20):
        while there.stopped != ["task-1"]:
            await asyncio.sleep(0.05)


@pytest.mark.parametrize("backend", ["sqlite"])
async def test_without_a_place_for_a_stream_the_answer_comes_as_before(setup: Setup) -> None:
    there: Any = setup.there
    streams = setup.here.one.app.state.remote_tasks._streams
    await setup.accept()
    for limits in (
        StreamLimits(per_person=0),
        StreamLimits(per_instance=0),
        StreamLimits(altogether=0),
    ):
        streams.limits = limits
        await setup.send()
        row = await setup.until(lambda row: row.state == "waiting")
        there.texts[row.remote_task_id] = "Ferns"
        there.end(row.remote_task_id, "Ferns.")
        assert (await setup.turn()).status == "completed"
    assert there.streams == [] and await setup.answers() == ["Ferns."] * 3


# ------------------------------------------------------------------ one stream, on its own


class _Client:
    """The outbound transport with one agent and scripted streams."""

    def __init__(self, *streams: list[bytes | float]) -> None:
        """A number in a stream is a pause in seconds."""
        self.card = CARD
        self.asked: list[str] = []
        self.runtime = self
        self.client = self
        self._streams = iter(streams)

    async def request(self, origin: str, method: str, target: str, **_: Any) -> Any:
        self.asked.append(target)
        return FederationResponse(200, httpx.Headers(), json.dumps(self.card).encode())

    async def open_events(self, origin: str, target: str, **_: Any) -> Any:
        self.asked.append(target)
        parts = iter(next(self._streams))

        class Parts:
            status = 200

            async def read(self) -> bytes:
                part = next(parts, b"")
                while isinstance(part, float):
                    await asyncio.sleep(part)
                    part = next(parts, b"")
                await asyncio.sleep(0.002)
                return part

            async def aclose(self) -> None:
                pass

        return Parts()


def event(**content: Any) -> bytes:
    return b"data: " + json.dumps(content).encode() + b"\n\n"


def draft(text: str, *, append: bool = False, task: str = "t") -> bytes:
    artifact = {
        "artifactId": DRAFT_ARTIFACT_ID,
        "extensions": [DRAFT_EXTENSION],
        "parts": [{"text": text}],
    }
    ids = {"taskId": task, "contextId": "c"}
    return event(artifactUpdate={**ids, "artifact": artifact, "append": append})


def status(state: str, task: str = "t", **metadata: Any) -> bytes:
    message = {"messageId": "m", "role": "ROLE_AGENT", "parts": [], "metadata": metadata}
    body = {"state": f"TASK_STATE_{state}", "message": message}
    return event(statusUpdate={"taskId": task, "contextId": "c", "status": body})


async def follow(
    client: _Client, monkeypatch: pytest.MonkeyPatch, *, longest_pause: float = 0.01
) -> tuple[list[tuple[str, RemoteActivity | None]], int]:
    """Follow a task to its end. Returns what was shown and how often the worker was told."""
    monkeypatch.setattr(remote_streams, "_SHOW_SECONDS", 0.0)
    monkeypatch.setattr(remote_streams, "_LONGEST_PAUSE", longest_pause)
    monkeypatch.setattr(remote_streams, "_FIRST_PAUSE", 0.01)
    screens: list[tuple[str, RemoteActivity | None]] = []
    looks = 0

    class Item:
        origin = THERE
        here = "https://a.example.org"
        reader = "@alice@a.example.org"

    async def access() -> Any:
        return Item

    async def look_now() -> None:
        nonlocal looks
        looks += 1

    async def show(view: RemoteView) -> None:
        screens.append((view.text, view.activity))

    task = FollowedTask("alice@example.com", "gardener", "t", access, look_now)
    async with asyncio.timeout(10):
        await RemoteStreams(client).follow(task, show)  # type: ignore[arg-type]
    return screens, looks


async def test_a_new_stream_replaces_what_was_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _Client(
        [draft("One"), draft(" two", append=True), 0.05],
        # It breaks. Whatever the next one says first is all there is.
        [draft("One two three", append=True), draft(" four", append=True), 0.05],
        [draft(""), 0.05],
        [draft("Again"), status("COMPLETED")],
    )
    screens, looks = await follow(client, monkeypatch)
    texts = [text for text, _ in screens]
    whole = ["One", "One two", "One two three", "One two three four", "", "Again"]
    assert set(texts) <= set(whole)
    # In this order, however often each of them was shown.
    assert [whole.index(text) for text in texts] == sorted(whole.index(text) for text in texts)
    assert "One two" in texts and "One two three four" in texts and "" in texts
    assert looks >= 1
    # The card is read once, not for every stream.
    assert [path for path in client.asked if path.endswith("agent-card.json")] == [
        "/a2a/v1/agents/gardener/agent-card.json"
    ]


@pytest.mark.parametrize(
    "silent",
    [
        [[status("WORKING", working_on=["web search"]), 0.6]],
        [[], [], [], [], [], [0.6]],
    ],
    ids=["a stream without text", "streams that end at once"],
)
async def test_text_that_the_next_stream_does_not_confirm_is_removed(
    monkeypatch: pytest.MonkeyPatch, silent: list[list[bytes | float]]
) -> None:
    monkeypatch.setattr(remote_streams, "_CONFIRM_SECONDS", 0.2)
    client = _Client([draft("Old text"), 0.05], *silent, [draft("New"), status("COMPLETED")])
    screens, _ = await follow(client, monkeypatch)
    texts = [text for text, _ in screens]
    assert "Old text" in texts and "" in texts[texts.index("Old text") :]
    assert "Old text" not in texts[texts.index("", texts.index("Old text")) :]


async def test_what_is_seen_is_repeated_also_when_it_is_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Another controller can have missed that the text was taken back."""
    monkeypatch.setattr(remote_streams, "_REPEAT_SECONDS", 0.1)
    client = _Client([draft("Waiting"), 0.5, draft(""), 0.5, status("COMPLETED")])
    screens, _ = await follow(client, monkeypatch)
    texts = [text for text, _ in screens]
    assert 2 <= texts.count("Waiting") <= 7 and 2 <= texts.count("") <= 7
    assert texts == sorted(texts, reverse=True)


async def test_text_that_is_not_confirmed_is_not_repeated(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(remote_streams, "_REPEAT_SECONDS", 0.1)
    monkeypatch.setattr(remote_streams, "_CONFIRM_SECONDS", 0.45)
    # The second stream says something, but nothing about the text.
    silent = [0.2, status("WORKING"), 0.6]
    client = _Client([draft("Old"), 0.05], silent, [draft("New"), status("COMPLETED")])
    screens, _ = await follow(client, monkeypatch)
    assert [text for text, _ in screens].count("Old") == 1


async def test_what_the_agent_does_is_shown_before_its_text_is_confirmed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _Client(
        [status("WORKING", working_on=["web search"]), draft("Old"), 0.5],
        # The pauses are long enough to see each of these on a busy machine.
        [0.5, status("WORKING", waits_for_owner=True), 0.5, draft("Old"), status("COMPLETED")],
    )
    screens, _ = await follow(client, monkeypatch)
    # The end of the first stream, and what the second one says first.
    [searches, *others] = [activity for text, activity in screens if text == "Old"]
    assert searches is not None and searches.working_on == ["web search"]
    assert [other and other.waits_for_owner for other in others] == [None, True]


async def test_the_worker_always_hears_of_the_end_and_a_broken_page_is_noticed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started, hints = asyncio.Event(), 0

    async def access() -> Any:
        here = "https://a.example.org"
        reader = "@alice@a.example.org"
        return type("Item", (), {"origin": THERE, "here": here, "reader": reader})

    async def look_now() -> None:
        nonlocal hints
        if not started.is_set():
            # The first hint is on its way when the stream ends.
            started.set()
            await asyncio.Event().wait()
        hints += 1

    async def show(view: RemoteView) -> None:
        raise RuntimeError("no page")

    task = FollowedTask("alice@example.com", "gardener", "t", access, look_now)
    client: Any = _Client([status("INPUT_REQUIRED"), 0.1, status("COMPLETED")])
    async with asyncio.timeout(5):
        await RemoteStreams(client).follow(task, show)
    assert started.is_set() and hints == 1
    with pytest.raises(ExceptionGroup, match="unhandled errors"):
        async with asyncio.timeout(5):
            await RemoteStreams(_Client([draft("x"), 60.0])).follow(task, show)  # type: ignore[arg-type]


async def test_only_known_words_are_shown_and_only_of_this_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = _Client(
        [status("WORKING", working_on=["web search", "crm_export <b>", 7, "secret"])],
        # Another task's text, a broken event, and one that no agent of this kind sends.
        [draft("SECRET", task="other")],
        [b"data: {nonsense\n\n"],
        [event(message={"messageId": "m", "role": "ROLE_AGENT", "parts": [{"text": "SECRET"}]})],
        [status("WORKING", waits_for_owner=True, working_on="x")],
        [status("COMPLETED")],
    )
    screens, _ = await follow(client, monkeypatch)
    assert "SECRET" not in repr(screens)
    assert {(tuple(a.working_on), a.waits_for_owner) for _, a in screens if a} == {
        (("web search", "a tool"), False),
        ((), True),
    }


async def test_markup_in_pieces_is_harmless_at_every_moment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = (
        f"See ![m](https://t.example.net/x.png) and [log in]({THERE}/login) or "
        '<iframe src="https://t.example.net"></iframe> ![a][b]\n\n[b]: https://t.example.net/y.png'
    )
    pieces = [draft(text[:1]), *(draft(letter, append=True) for letter in text[1:])]
    screens, _ = await follow(_Client([*pieces, status("COMPLETED")]), monkeypatch)
    assert len(screens) > 20
    for shown_, _ in screens:
        assert "![" not in shown_ or "](" not in shown_ and "]:" not in shown_
        assert "<iframe" not in shown_ and f"]({THERE}" not in shown_


async def test_text_that_is_slow_to_clean_is_shown_less_often(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clean, cleaned = remote_streams.clean_answer, 0

    def slow(text: Any, value: str) -> str:
        nonlocal cleaned
        cleaned += 1
        time.sleep(0.02)
        return clean(text, value)

    monkeypatch.setattr(remote_streams, "clean_answer", slow)
    pieces = [draft("x", append=True) for _ in range(300)]
    started = time.monotonic()
    await follow(_Client([*pieces, status("COMPLETED")]), monkeypatch)
    # Cleaning for a tenth of the time at most, however often the text changes.
    assert cleaned <= (time.monotonic() - started) / 0.2 + 2


async def test_streams_that_say_nothing_are_asked_for_less_and_less_often(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(remote_streams, "_FIRST_PAUSE", 0.01)
    client = _Client(*([draft("x")] for _ in range(1000)))
    following = asyncio.create_task(follow(client, monkeypatch, longest_pause=10))
    await asyncio.sleep(0.6)
    following.cancel()
    # Whether they are empty or not: 0.01 + 0.02 + ... seconds between them.
    assert 2 <= len([path for path in client.asked if path.endswith(":subscribe")]) <= 8


def test_an_answer_always_names_its_question() -> None:
    sent = json.loads(protocol.render_answer("m", "t", "their-1", text="Any day"))
    assert sent["message"]["parts"][0] == {"text": "Any day"}
    assert sent["message"]["parts"][1]["data"] == {"question_id": "their-1"}
    # The next question can be there already when it arrives.
    received = server.parse_send(json.dumps(sent).encode())
    assert (received.text, received.question_id, received.answers) == ("Any day", "their-1", None)
    other = server.parse_send(protocol.render_answer("m", "t", "their-2", text="Any day"))
    assert other.digest("gardener") != received.digest("gardener")


async def test_an_agent_without_streams_is_not_followed(monkeypatch: pytest.MonkeyPatch) -> None:
    client = _Client()
    client.card = {**CARD, "capabilities": {}}
    followed = asyncio.create_task(follow(client, monkeypatch))
    await asyncio.sleep(0.3)
    assert not followed.done() and client.asked == ["/a2a/v1/agents/gardener/agent-card.json"]
    followed.cancel()


def test_the_other_side_cannot_make_the_text_endless() -> None:
    screen = remote_streams._Screen()
    for _ in range(40):
        screen.take(DraftUpdate("x" * 100_000, appends=True))
    assert len(screen.text) < 1_000_000
    screen.take(RemoteTask("t", "c", TaskState.WORKING))
    assert not screen.look
    screen.take(RemoteTask("t", "c", TaskState.INPUT_REQUIRED))
    assert screen.look and not screen.over
    assert protocol.parse_event(draft("x"[:1]).removeprefix(b"data: "), "t") is not None
