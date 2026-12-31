"""What one other instance, external agent or program sends never holds up everybody else.

It costs work in proportion to its size, no step of it keeps the event loop waiting, and nobody
gets all of the threads (docs/specs/08-federation.md, section 6.7).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import threading
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from starlette.requests import Request
from starlette.responses import Response, StreamingResponse

from cognis.core.a2a import remote_streams
from cognis.core.a2a.remote_streams import clean_answer
from cognis.core.federation import wire
from cognis.core.federation.foreign_content import MAX_TEXT_CHARS, ForeignContentError, ForeignText
from cognis.core.federation.foreign_work import foreign_work
from cognis.core.federation.identity import InstanceOrigin
from cognis.core.federation.streams import EventTooLargeError, read_events
from cognis.core.federation.text import clean_line
from cognis.core.federation.transport import FederationStream
from cognis.core.federation.wire import MAX_VALUES, check_values, load_json_object
from cognis.core.pinned_transport import PinnedDestinationTransport
from cognis.providers.a2a import server
from cognis.providers.a2a.external import Binding, Endpoint
from tests.unit.a2a_client_env import GARDENER_PROMPT, Chat, add_agent
from tests.unit.external_agents_env import Setup, begin, outside, part
from tests.unit.test_a2a_external import shown

AGENT = InstanceOrigin("https://agent.example.net")
HERE = InstanceOrigin("https://k.example.org")
MEGABYTE = 1024 * 1024


@pytest.fixture
async def setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Setup]:
    async with outside("sqlite", tmp_path, monkeypatch) as running:
        await add_agent(running.app, "gardener", GARDENER_PROMPT, display_name="Gardener")
        yield running


# --- The stream of an agent ---


def result(number: int, *parts: dict[str, Any]) -> bytes:
    """An event that says that the agent wrote a result."""
    artifact = {"artifactId": f"a{number}", "parts": list(parts)}
    update = {"taskId": "t", "contextId": "c", "artifact": artifact}
    return json.dumps({"artifactUpdate": update}, separators=(",", ":")).encode()


def in_small_parts() -> list[bytes]:
    """One event that does not end."""
    return [b"data: ", *[b"xxxxxxxx"] * (192 * 1024 // 8)]


def one_long_list() -> list[bytes]:
    """Valid events, each below the limit of 4 MiB."""
    return [b"data: " + result(0, {"data": [0] * (MEGABYTE * 3 // 2)}) + b"\n\n"] * 4


def small_results() -> list[bytes]:
    return [b"data: " + result(0, {"text": "x"}) + b"\n\n"] * 50


def long_result() -> list[bytes]:
    return [b"data: " + result(0, {"text": "word " * 20_000}) + b"\n\n"]


async def follow(setup: Setup, written: Callable[[], list[bytes]]) -> tuple[Chat, asyncio.Event]:
    """Let alice wait for an agent whose stream is this. Set the event to end its work."""
    listening, released = asyncio.Event(), asyncio.Event()

    async def work(context: Any, updater: Any, queue: Any) -> None:
        await begin(context, updater, queue)
        await released.wait()
        await updater.complete(updater.new_agent_message([part("Done.")]))

    async def stream(request: Request) -> Response | None:
        if not request.url.path.endswith(":subscribe") or listening.is_set():
            return None
        listening.set()
        task_id = request.url.path.split("/")[-1].partition(":")[0]

        async def body() -> AsyncIterator[bytes]:
            for piece in written():
                yield piece.replace(b'"taskId":"t"', f'"taskId":"{task_id}"'.encode())

        return StreamingResponse(body(), media_type="text/event-stream")

    setup.agent.work, setup.agent.before = work, stream
    chat = await Chat.start(setup.app, (await setup.add())["agent_id"])
    await chat.send("When does the first train go?")
    async with asyncio.timeout(30):
        await listening.wait()
    return chat, released


@pytest.mark.parametrize("written", [in_small_parts, one_long_list])
async def test_the_stream_of_an_agent_never_stops_this_instance(
    setup: Setup, written: Callable[[], list[bytes]]
) -> None:
    """Alice talks to an agent. Everybody else waits as long as nothing else runs."""
    chat, released = await follow(setup, written)
    pauses = []
    for _ in range(100):
        started = time.monotonic()
        await asyncio.sleep(0.05)
        pauses.append(time.monotonic() - started)
    released.set()
    await chat.idle()
    # Far above what a busy machine needs for a turn of the loop.
    assert max(pauses) < 3


async def test_a_stream_that_takes_long_to_read_is_read_with_pauses(
    setup: Setup, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Otherwise an agent has a processor for itself for as long as it wants."""
    read = []

    def slow(clock: Callable[[], float], work: Callable[[], Any]) -> tuple[Any, float]:
        # Cleaning has a clock of its own.
        if clock is time.thread_time:
            read.append(work)
        return work(), 1.0

    monkeypatch.setattr(remote_streams, "_timed", slow)
    chat, released = await follow(setup, small_results)
    await asyncio.sleep(3)
    seen = len(read)
    released.set()
    await chat.idle()
    # Two seconds are free, and each further one makes the next event wait for ten.
    assert 1 <= seen <= 3


@pytest.fixture
def read_by(monkeypatch: pytest.MonkeyPatch) -> dict[bool, list[int]]:
    """The sizes of everything that was read: on the event loop, and in other threads."""
    loop, sizes = threading.get_ident(), {True: [0], False: [0]}

    def note(data: bytes, limit: int) -> None:
        sizes[threading.get_ident() == loop].append(len(data))
        check_values(data, limit)

    monkeypatch.setattr("cognis.providers.a2a.external.check_values", note)
    monkeypatch.setattr("cognis.providers.a2a.reading.check_values", note)
    return sizes


async def test_an_event_is_not_read_on_the_event_loop(
    setup: Setup, read_by: dict[bool, list[int]]
) -> None:
    chat, released = await follow(setup, long_result)
    async with asyncio.timeout(30):
        while max(max(sizes) for sizes in read_by.values()) < 100_000:
            await asyncio.sleep(0.05)
    released.set()
    await chat.idle()
    assert max(read_by[True]) == 0


async def test_a_long_answer_is_not_read_on_the_event_loop(
    setup: Setup, read_by: dict[bool, list[int]]
) -> None:
    """An answer has its files inside, so it can have many megabytes."""

    async def work(context: Any, updater: Any, queue: Any) -> None:
        await begin(context, updater, queue)
        await updater.add_artifact([part("word " * 20_000)])
        await updater.complete()

    setup.agent.work = work
    setup.agent.speak_jsonrpc()
    chat = await Chat.start(setup.app, (await setup.add())["agent_id"])
    await chat.send("Tell me everything about trains.")
    await chat.idle()
    assert max(read_by[False]) > 100_000 and max(read_by[True]) == 0


async def test_a_result_is_shown_once_the_long_one_before_it_got_shorter(setup: Setup) -> None:
    """Until then the first one takes all of the room that there is."""

    def written() -> list[bytes]:
        results = [result(0, {"text": "a" * 750_000}), result(1, {"text": "B"})]
        return [b"data: " + event + b"\n\n" for event in (*results, result(0, {"text": "a"}))]

    chat, released = await follow(setup, written)
    async with asyncio.timeout(30):
        while await shown(setup, chat) != "a\n\nB":
            await asyncio.sleep(0.05)
    released.set()
    await chat.idle()


@pytest.mark.parametrize("binding", list(Binding))
def test_many_results_are_not_written_again_for_each_one(binding: Binding) -> None:
    """Every new result would bring the text of all others again."""
    reader = Endpoint(AGENT, binding, "/a2a").reader("t")
    received = written = 0
    for number in range(2000):
        event = result(number, {"text": "x"})
        if binding is Binding.JSONRPC:
            event = b'{"jsonrpc":"2.0","id":"1","result":%b}' % event
        received += len(event)
        written += sum(len(update.text) for update in reader.read(event))  # type: ignore[union-attr]
    assert 0 < written <= received


# --- Events, whoever sends them ---


class Parts:
    """A stream that arrives in these parts."""

    def __init__(self, parts: list[bytes]) -> None:
        self._parts = iter([*parts, b""])

    async def read(self) -> bytes:
        return next(self._parts)


async def events_in(parts: list[bytes], limit: int = MEGABYTE) -> list[bytes]:
    return [event async for event in read_events(Parts(parts), limit)]  # type: ignore[arg-type]


async def test_an_event_in_small_parts_is_not_read_again_for_each_part() -> None:
    """The same reader takes the news of shared documents, chats and projects."""
    parts = [b"data: ", *[b"xxxxxxxx"] * (768 * 1024 // 8), b"\n\n"]
    started = time.process_time()
    assert [len(event) for event in await events_in(parts)] == [768 * 1024]
    spent = time.process_time() - started
    # Each part takes about a microsecond. Together they would search through 38 gigabytes.
    assert spent < 3


@pytest.mark.parametrize("line", [b"\n", b"\r\n"])
async def test_the_end_of_an_event_is_found_wherever_the_parts_begin(line: bytes) -> None:
    content = line.join([b": hello", b"", b"data: a", b"data:b", b"", b"data: c", b"", b""])
    for first in range(len(content) + 1):
        for second in range(first, len(content) + 1):
            parts = [content[:first], content[first:second], content[second:]]
            assert await events_in([piece for piece in parts if piece]) == [b"a\nb", b"c"]
    assert await events_in([bytes([letter]) for letter in content]) == [b"a\nb", b"c"]


@pytest.mark.parametrize("line", [b"\n", b"\r\n"])
async def test_an_event_has_the_same_limit_with_either_line_end(line: bytes) -> None:
    event = b"data: " + b"x" * 94
    for size in (1, 40, 200):
        content = event + 2 * line
        parts = [content[at : at + size] for at in range(0, len(content), size)]
        assert await events_in(parts, 100) == [b"x" * 94]
        with pytest.raises(EventTooLargeError):
            await events_in(parts, 99)


@pytest.mark.parametrize("end", [b"\n", b"\r\n"])
async def test_an_event_has_no_more_lines_than_json_that_is_easy_to_read(end: bytes) -> None:
    lines = json.dumps([0] * 9000, indent=1).encode().split(b"\n")
    readable = b"".join(b"data: %b%b" % (line, end) for line in lines) + end
    [event] = await events_in([readable])
    assert json.loads(event) == [0] * 9000
    for many in (b"data:\n" * (MEGABYTE // 6), b"data:a\rdata:b\n" * 6000):
        with pytest.raises(EventTooLargeError):
            await events_in([many + b"\n"], 4 * MEGABYTE)


def in_chunks(content: bytes) -> bytes:
    return b"%x\r\n%b\r\n" % (len(content), content)


@pytest.mark.parametrize(
    "body",
    [
        in_chunks(b"x") * 100_000,
        in_chunks(b"\n" * 60_000) * 300,
        in_chunks(b":\n\n" * 20_000) * 300,
    ],
    ids=["tiny parts", "blank lines", "comments"],
)
async def test_a_stream_of_nothing_leaves_time_for_everybody_else(body: bytes) -> None:
    """All of it comes at once, and each part and event takes as long to read as a large one."""

    async def send(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n")
        with contextlib.suppress(ConnectionError):
            writer.write(body)
            await writer.drain()
        writer.transport.abort()

    peer = await asyncio.start_server(send, "127.0.0.1", 0)
    address = f"http://127.0.0.1:{peer.sockets[0].getsockname()[1]}/"
    transport = PinnedDestinationTransport(lambda url: (url.host,), endpoint_name="Agent")
    async with httpx.AsyncClient(transport=transport) as client:
        response = await client.send(client.build_request("GET", address), stream=True)
        stream = FederationStream(response, 64 * MEGABYTE, 60, contextlib.nullcontext, lasting=True)

        async def read() -> None:
            async for _ in read_events(stream, MEGABYTE):
                pass

        reading = asyncio.create_task(read())
        await asyncio.sleep(0.1)
        started, used = time.monotonic(), time.thread_time()
        await asyncio.sleep(3)
        share = (time.thread_time() - used) / (time.monotonic() - started)
        reading.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await reading
        await response.aclose()
    peer.close()
    # Of a processor. It would take all of it.
    assert share < 0.7


# --- JSON ---


@pytest.mark.parametrize(
    "content",
    [
        "[" + "0," * MAX_VALUES + "0]",
        '{"a":' + "[" * (MAX_VALUES + 1),
        '["x' + '","' * MAX_VALUES + '"]',
        "[" + "{}," * (MAX_VALUES // 2) + "[],0]",
    ],
    ids=["numbers", "nested", "texts", "objects"],
)
def test_json_with_too_many_values_is_refused_before_it_is_parsed(
    content: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    parsed = []
    monkeypatch.setattr(wire.json, "loads", lambda *_, **__: parsed.append(1))
    with pytest.raises(ValueError, match="too many values"):
        load_json_object(content.encode())
    assert not parsed


def test_marks_inside_of_a_text_are_no_values() -> None:
    text = 'He said: "[a, b], {c}, \\" and \\\\' * MAX_VALUES
    assert load_json_object(json.dumps({"text": text}).encode()) == {"text": text}


def test_a_message_of_a_program_has_a_limited_number_of_values() -> None:
    message = {"messageId": "m", "role": "ROLE_USER", "parts": [{"text": ", " * 40_000 + "x"}]}
    assert server.parse_send(json.dumps({"message": message}).encode()).message_id == "m"
    message["metadata"] = {"a": [0] * 30_000}
    with pytest.raises(server.A2ARequestError) as refused:
        server.parse_send(json.dumps({"message": message}).encode())
    assert refused.value.status == 400


# --- Texts ---


def test_a_text_is_not_read_much_further_than_it_is_shown() -> None:
    assert clean_line("\u200b" * 100 + "x", 20) == "x"
    assert clean_line("\u200b" * 100_000 + "x", 20) == ""
    text = ForeignText(AGENT, here=HERE)
    with pytest.raises(ForeignContentError):
        text.text("x" * (MAX_TEXT_CHARS + 1))
    shown = clean_answer(text, "x" * 2 * MAX_TEXT_CHARS)
    assert len(shown) < MAX_TEXT_CHARS and shown.endswith("x\n\n…")


def test_an_address_with_very_many_names_costs_no_more_than_its_length() -> None:
    """Each of them could be the host, so each would be judged."""
    text = ForeignText(AGENT, here=HERE)
    spent = []
    for names in ("aa" * 500_000, "a@" * 500_000):
        started = time.process_time()
        shown = text.text(f"http://{names}k.example.org/settings")
        spent.append(time.process_time() - started)
    # It is no link any more.
    assert "http://" not in shown.replace("http:\u2060", "")
    # It was several hundred times as much.
    assert spent[1] < 10 * spent[0] + 0.3


# --- Threads ---


async def test_neither_a_peer_nor_a_person_has_all_threads() -> None:
    release = threading.Event()
    running: list[str] = []

    def work(name: str) -> str:
        running.append(name)
        release.wait(30)
        return name

    asked = [
        asyncio.create_task(foreign_work(person, peer, work, f"{person} {peer}"))
        for person, peer in [
            # A person with many agents, and an agent that many people use.
            *[("alice", f"agent-{number}") for number in range(10)],
            *[(f"person-{number}", "busy") for number in range(10)],
            ("bob", "quiet"),
            # The rest of this instance needs threads as well.
            ("carol", "silent"),
        ]
    ]
    try:
        async with asyncio.timeout(10):
            while len(running) < 4:
                await asyncio.sleep(0.01)
        await asyncio.sleep(0.2)
        assert sorted(running) == [
            "alice agent-0",
            "alice agent-1",
            "bob quiet",
            "person-0 busy",
        ]
    finally:
        release.set()
    # Everybody has their turn, in the end.
    assert len(await asyncio.gather(*asked)) == 22


async def test_a_place_is_taken_until_its_thread_is_done() -> None:
    """A thread cannot be stopped, so giving up is no way to get more of them."""
    release, running = threading.Event(), []

    def work(number: int) -> None:
        running.append(number)
        release.wait(30)

    given_up = asyncio.create_task(foreign_work("alice", "agent", work, 1))
    waiting = asyncio.create_task(foreign_work("alice", "agent", work, 2))
    next_one = asyncio.create_task(foreign_work("alice", "agent", work, 3))
    try:
        async with asyncio.timeout(10):
            while not running:
                await asyncio.sleep(0.01)
        given_up.cancel()
        # This one had none yet, and leaves no place behind that nobody gives back.
        waiting.cancel()
        await asyncio.sleep(0.2)
        assert running == [1] and not given_up.done()
    finally:
        release.set()
    async with asyncio.timeout(10):
        await next_one
    assert running == [1, 3]
    await asyncio.wait([given_up, waiting])
    assert given_up.cancelled() and waiting.cancelled()
