"""The session host with a small in-memory adapter; no harness binary is involved."""

from __future__ import annotations

import asyncio
import sys
import time
import traceback
from collections.abc import AsyncIterator, Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest

from cognis.core.context_projection import tool_result_ceiling_chars
from cognis.core.untrusted_content import untrusted_frame_max_overhead
from cognis.executor.harness.adapter import ExchangeSink, Outcome, SessionSpec, Turn
from cognis.executor.harness.claude import MCP_RESULT_MAX_CHARS
from cognis.executor.harness.host import HarnessHost
from cognis.executor.harness.install import HarnessRelease
from cognis.providers.llm.harness_contracts import (
    HARNESS_TRANSCRIPT_PART_BYTES,
    HarnessConfig,
    HarnessKind,
    HarnessRuntimeConfig,
    HarnessTranscriptEvent,
)
from tests.support.harness import Exchange, Session, assistant, transcript_part, user


class FakeSession:
    """Answers every exchange with one text and writes one transcript entry."""

    def __init__(self, adapter: FakeAdapter, spec: SessionSpec) -> None:
        self.adapter = adapter
        self.spec = spec
        self.native_session_id = (
            spec.native_session_id if spec.native_session_id and not spec.fork else "native-new"
        )
        self.alive = True
        self.turns: list[Turn] = []
        self.interrupted = False

    def accepts(self, turn: Turn) -> bool:
        return all(message.role != "assistant" for message in turn.delta)

    async def exchange(self, turn: Turn, sink: ExchangeSink) -> Outcome:
        self.turns.append(turn)
        sink.text("partial")
        try:
            await self.adapter.answer()
        except asyncio.CancelledError:
            self.interrupted = True
            raise
        self.adapter.count += 1
        entries = [*self.adapter.exchange_entries, {"n": self.adapter.count}]
        sink.event(HarnessTranscriptEvent(entries=entries))
        return Outcome(
            response_id=f"response-{self.adapter.count}",
            finish_reason="stop",
            usage={"prompt_tokens": 1},
            transcript_complete=self.adapter.transcript_complete,
        )

    async def close(self) -> None:
        self.alive = False
        await self.adapter.closing()
        self.adapter.running.discard(self)


class FakeAdapter:
    usage_profile = "anthropic"
    release = HarnessRelease(
        kind=HarnessKind.CLAUDE_CODE,
        version="2.4.0",
        binary="fake/run",
        version_file="fake/_cli_version.py",
        wheels={},
    )

    def __init__(self) -> None:
        self.sessions: list[FakeSession] = []
        self.running: set[FakeSession] = set()
        self.count = 0
        self.transcript_complete = True
        self.exchange_entries: list[dict[str, Any]] = []
        self.answer: Callable[[], Awaitable[None]] = self._at_once
        self.closing: Callable[[], Awaitable[None]] = self._at_once

    async def _at_once(self) -> None:
        return None

    def open(self, spec: SessionSpec) -> FakeSession:
        session = FakeSession(self, spec)
        self.sessions.append(session)
        self.running.add(session)
        return session


class Env:
    """A host with the fake adapter."""

    def __init__(self, tmp_path: Path) -> None:
        self.adapter = FakeAdapter()
        self.data_dir = tmp_path / "data"
        self.installation = tmp_path / "installed"
        binary = self.installation / "fake/run"
        binary.parent.mkdir(parents=True)
        binary.write_text("")
        binary.chmod(0o755)
        (binary.parent / "_cli_version.py").write_text('__cli_version__ = "2.4.0"\n')
        self.host = HarnessHost([self.adapter], self.data_dir)

    async def configure(self, **settings: Any) -> None:
        config = HarnessRuntimeConfig(claude_code_path=str(self.installation))
        # ``model_copy`` allows idle times below the contract's minimum.
        await self.host.configure(config.model_copy(update=settings))

    def session(self, **values: Any) -> Session:
        return Session(self.host, HarnessConfig(model="m", system_prompt="p"), **values)

    @property
    def live(self) -> int:
        count = self.host.status()["claude_code"]["live_sessions"]
        assert isinstance(count, int)
        return count


@pytest.fixture
async def env(tmp_path: Path) -> AsyncIterator[Env]:
    env = Env(tmp_path)
    await env.configure()
    yield env
    await env.host.close()
    assert env.adapter.running == set()
    assert list((env.data_dir / "harness/run").glob("*")) == []


def _start(session: Session, *delta: dict[str, Any], **changes: Any) -> asyncio.Task[Exchange]:
    return asyncio.create_task(session.send(*delta, **changes))


async def _busy(env: Env, session: Session) -> asyncio.Task[Exchange]:
    """Start an exchange that never finishes by itself."""
    started = asyncio.Event()

    async def forever() -> None:
        started.set()
        await asyncio.Event().wait()

    env.adapter.answer = forever
    task = _start(session, user("long"))
    await asyncio.wait_for(started.wait(), 5)
    env.adapter.answer = env.adapter._at_once
    return task


async def test_live_session_takes_the_next_delta(env: Env) -> None:
    session = env.session()
    first = await session.send(user("a"))
    assert first.text == "partial"
    assert first.result is not None and first.result["native_version"] == "2.4.0"
    await session.send(user("b"))
    (native,) = env.adapter.sessions
    assert [t.delta[0].content[0].text for t in native.turns] == ["a", "b"]  # type: ignore[union-attr]


@pytest.mark.parametrize("change", ["config", "assistant"])
async def test_reopens_from_its_own_transcript_without_an_upload(env: Env, change: str) -> None:
    session = env.session()
    await session.send(user("a"))
    if change == "config":
        session.config = HarnessConfig(model="other", system_prompt="p")
        await session.send(user("b"))
    else:
        await session.send(assistant("foreign"), user("b"))
    first, second = env.adapter.sessions
    assert not first.alive
    assert second.spec.native_session_id == first.native_session_id
    assert second.spec.transcript[None].read_text() == '{"n": 1}\n{"n": 2}\n'
    assert second.spec.config == session.config
    assert env.live == 1


async def test_reopening_removes_the_directory_of_the_old_process(env: Env) -> None:
    session = env.session(anchor="x", entries=[{"n": 0}], native_session_id="s")
    await session.send(user("a"), transcript=await session.upload())
    for number in range(2):
        old = env.adapter.sessions[-1].spec
        (old.directory / "copy").write_text("synthetic")
        there_while_it_ran: list[bool] = []

        async def look(
            directory: Path = old.directory, seen: list[bool] = there_while_it_ran
        ) -> None:
            seen.append(directory.exists())

        env.adapter.closing = look
        session.config = HarnessConfig(model=f"other-{number}", system_prompt="p")
        assert (await session.send(user("b"))).result is not None
        assert there_while_it_ran == [True]
        assert not old.directory.exists()
        assert env.adapter.sessions[-1].spec.directory.exists()
        assert env.adapter.sessions[-1].spec.transcript[None].exists()


async def test_refreshed_token_of_the_same_account_reaches_a_new_process(env: Env) -> None:
    session = env.session(fingerprint="account", api_key="first-token")
    await session.send(user("a"))
    session.api_key = "second-token"
    answer = await session.send(user("b"))
    assert answer.result is not None
    first, second = env.adapter.sessions
    assert not first.alive
    assert second.spec.credential.api_key == "second-token"
    assert second.spec.native_session_id == first.native_session_id
    assert second.spec.transcript[None].exists()


async def test_unknown_anchor_needs_a_transcript(env: Env) -> None:
    session = env.session(anchor="response-9")
    answer = await session.send(user("a"))
    assert answer.error["code"] == "harness_session_missing"
    assert answer.done["done"] is True
    assert env.adapter.sessions == []

    session.entries = [{"n": 9}]
    session.native_session_id = "stored"
    answer = await session.send(user("a"), transcript=await session.upload())
    assert answer.result is not None and answer.result["native_session_id"] == "stored"
    # The upload is used up.
    session.anchor = "response-8"
    missing = await session.send(user("b"))
    assert missing.error["code"] == "harness_session_missing"


async def test_transcript_of_another_major_version_is_refused(env: Env) -> None:
    session = env.session(anchor="x", entries=[{}], native_session_id="s")
    source = {**await session.upload(), "native_version": "3.0.0"}
    answer = await session.send(user("a"), transcript=source)
    assert answer.error["code"] == "harness_version_mismatch"


async def test_failure_closes_the_session_without_a_result(env: Env) -> None:
    session = env.session()

    async def fail() -> None:
        raise RuntimeError("synthetic")

    env.adapter.answer = fail
    answer = await session.send(user("a"))
    assert answer.result is None and answer.done["finish_reason"] == "error"
    assert env.live == 0


async def test_incomplete_transcript_is_reported_and_not_kept(env: Env) -> None:
    env.adapter.transcript_complete = False
    session = env.session()
    chunks = [c async for c in env.host.stream_complete(session.request(user("a")))]
    result = Exchange(chunks).result
    assert result is not None and result["transcript_complete"] is False
    assert env.live == 0


async def test_leaving_the_stream_interrupts_and_frees_the_slot(env: Env) -> None:
    session = env.session()
    task = await _busy(env, session)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert env.adapter.sessions[0].interrupted
    assert env.live == 0
    assert (await session.send(user("again"))).result is not None


async def test_stale_epoch_is_refused(env: Env) -> None:
    session = env.session(epoch=3)
    await session.send(user("a"))
    old = await session.send(user("b"), epoch=2)
    assert old.error["code"] == "harness_stale_epoch"
    assert env.adapter.sessions[0].alive
    # A closed session keeps its epoch.
    await env.host.close_session({"harness_session_id": session.session_id, "epoch": 4})
    old = await session.send(user("b"), epoch=3)
    assert old.error["code"] == "harness_stale_epoch"


async def test_newer_epoch_takes_over_a_running_exchange(env: Env) -> None:
    session = env.session()
    running = await _busy(env, session)
    taken = await session.send(user("new"), epoch=2, anchor=None)
    assert taken.result is not None
    assert env.adapter.sessions[0].interrupted
    assert (await running).error["code"] == "harness_stale_epoch"
    assert len(env.adapter.running) == 1


async def test_second_exchange_with_the_same_epoch_leaves_the_running_one(env: Env) -> None:
    session = env.session()
    release, started = asyncio.Event(), asyncio.Event()

    async def held() -> None:
        started.set()
        await release.wait()

    env.adapter.answer = held
    running = _start(session, user("a"))
    await asyncio.wait_for(started.wait(), 5)
    async with asyncio.timeout(5):
        for anchor in (None, "response-9"):
            again = await session.send(user("a"), anchor=anchor)
            assert again.error["code"] == "harness_stale_epoch"
    release.set()
    assert (await running).result is not None
    assert len(env.adapter.sessions) == 1
    assert (await session.send(user("b"))).result is not None


async def test_retry_waits_for_the_interrupted_exchange_of_its_epoch(env: Env) -> None:
    session = env.session()
    running = await _busy(env, session)
    closing, closed = asyncio.Event(), asyncio.Event()

    async def slowly() -> None:
        closing.set()
        await closed.wait()

    env.adapter.closing = slowly
    running.cancel()
    await asyncio.wait_for(closing.wait(), 5)
    retry = _start(session, user("again"))
    await asyncio.sleep(0.05)
    closed.set()
    assert (await retry).result is not None
    await asyncio.wait({running})


async def test_newer_epoch_adopts_an_idle_session_at_the_same_anchor(env: Env) -> None:
    session = env.session()
    await session.send(user("a"))
    session.epoch = 2
    await session.send(user("b"))
    assert len(env.adapter.sessions) == 1


async def test_other_credential_never_reuses_a_session(env: Env) -> None:
    session = env.session()
    await session.send(user("a"))
    session.api_key = "synthetic-key-other0"
    answer = await session.send(user("b"))
    assert answer.error["code"] == "harness_session_missing"
    assert env.live == 0


async def test_capacity_evicts_the_oldest_idle_session(env: Env) -> None:
    await env.configure(max_sessions=2)
    sessions = [env.session() for _ in range(3)]
    for session in sessions:
        assert (await session.send(user("a"))).result is not None
    assert [s.alive for s in env.adapter.sessions] == [False, True, True]
    assert env.live == 2


async def test_evicted_session_does_not_end_the_exchange_that_took_its_slot(env: Env) -> None:
    await env.configure(max_sessions=1)
    evicted, other = env.session(), env.session()
    await evicted.send(user("a"))
    closing, closed = asyncio.Event(), asyncio.Event()

    async def slowly() -> None:
        closing.set()
        await closed.wait()

    env.adapter.closing = slowly
    taking = _start(other, user("b"))
    await asyncio.wait_for(closing.wait(), 5)
    returning = _start(evicted, user("c"))
    await asyncio.sleep(0.05)
    closed.set()
    assert (await taking).result is not None
    assert (await returning).error["code"] == "harness_session_missing"


async def test_invalid_request_does_not_quote_the_credential(env: Env) -> None:
    request = env.session(api_key="synthetic-key-secret").request(user("a"))
    request.request_kwargs["harness"]["credential"]["kind"] = "unknown"
    with pytest.raises(ValueError, match="Invalid") as error:
        async for _ in env.host.stream_complete(request):
            pass
    assert "synthetic-key-secret" not in "".join(traceback.format_exception(error.value))


async def _held(env: Env, session: Session) -> tuple[asyncio.Task[Exchange], asyncio.Event]:
    """Start an exchange that answers when the returned event is set."""
    started, release = asyncio.Event(), asyncio.Event()

    async def held() -> None:
        started.set()
        await release.wait()

    env.adapter.answer = held
    task = _start(session, user("long"))
    await asyncio.wait_for(started.wait(), 5)
    env.adapter.answer = env.adapter._at_once
    return task, release


async def test_a_request_waits_for_a_busy_slot(env: Env) -> None:
    await env.configure(max_sessions=1)
    running, release = await _held(env, env.session())
    waiting = _start(env.session(), user("a"))
    await asyncio.sleep(0.2)
    assert not waiting.done()
    release.set()
    assert (await asyncio.wait_for(waiting, 5)).result is not None
    assert (await running).result is not None


async def test_a_request_gives_up_waiting_for_a_slot(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("cognis.executor.harness.host.SLOT_WAIT_SECONDS", 0.3)
    await env.configure(max_sessions=1)
    running = await _busy(env, env.session())
    started = time.monotonic()
    refused = await env.session().send(user("a"))
    assert refused.error["code"] == "harness_capacity"
    assert time.monotonic() - started >= 0.3
    running.cancel()
    await asyncio.wait({running})
    assert (await env.session().send(user("a"))).result is not None


async def test_a_cancelled_request_leaves_its_place_in_the_queue(env: Env) -> None:
    await env.configure(max_sessions=1)
    running, release = await _held(env, env.session())
    first = _start(env.session(), user("a"))
    await asyncio.sleep(0.1)
    second = _start(env.session(), user("b"))
    await asyncio.sleep(0.1)
    first.cancel()
    await asyncio.wait({first})
    release.set()
    assert (await asyncio.wait_for(second, 5)).result is not None
    await running


async def test_a_request_replaced_while_waiting_passes_the_slot_on(env: Env) -> None:
    await env.configure(max_sessions=1)
    started, release = asyncio.Event(), asyncio.Event()

    async def failing() -> None:
        # A failed answer ends its session, which frees one slot.
        started.set()
        await release.wait()
        raise RuntimeError("provider failed")

    env.adapter.answer = failing
    running = _start(env.session(), user("long"))
    await asyncio.wait_for(started.wait(), 5)
    env.adapter.answer = env.adapter._at_once
    replaced = env.session()
    first = _start(replaced, user("a"))
    await asyncio.sleep(0.1)
    second = _start(env.session(), user("b"))
    await asyncio.sleep(0.1)
    # A newer owner of the first request's session closes it meanwhile.
    await env.host.close_session({"harness_session_id": replaced.session_id, "epoch": 2})
    release.set()
    assert (await asyncio.wait_for(first, 5)).error["code"] == "harness_stale_epoch"
    assert (await asyncio.wait_for(second, 5)).result is not None
    await running


async def test_idle_session_closes(env: Env) -> None:
    await env.configure(idle_seconds=0.05)
    await env.session().send(user("a"))
    async with asyncio.timeout(5):
        while env.live:
            await asyncio.sleep(0.01)
    assert env.adapter.running == set()


async def test_session_whose_process_died_frees_its_slot(env: Env) -> None:
    await env.session().send(user("a"))
    env.adapter.sessions[0].alive = False
    env.adapter.sessions[0].spec.on_exit()
    async with asyncio.timeout(5):
        while env.live:
            await asyncio.sleep(0.01)


@pytest.mark.parametrize("end", ["shutdown", "close"])
async def test_closing_that_just_began_is_awaited(env: Env, end: str) -> None:
    session = env.session()
    await session.send(user("a"))
    env.adapter.sessions[0].spec.on_exit()  # Schedules the closing.
    if end == "shutdown":
        await env.host.close()
    else:
        await env.host.close_session({"harness_session_id": session.session_id, "epoch": 1})
    assert env.adapter.running == set()
    assert env.live == 0


async def test_ephemeral_exchange_leaves_nothing(env: Env) -> None:
    answer = await env.session().send(user("title"), ephemeral=True)
    assert answer.text == "partial"
    assert answer.events("transcript") == []
    assert env.live == 0


async def test_not_installed(tmp_path: Path) -> None:
    host = HarnessHost([FakeAdapter()], tmp_path)
    await host.configure(HarnessRuntimeConfig(auto_install=False))
    session = Session(host, HarnessConfig(model="m", system_prompt="p"))
    assert (await session.send(user("a"))).error["code"] == "harness_not_installed"
    assert host.status()["claude_code"]["live_sessions"] == 0
    await host.close()


async def test_shutdown_ends_busy_and_idle_sessions(env: Env) -> None:
    await env.session().send(user("a"))
    running = await _busy(env, env.session())
    await env.host.close()
    assert env.adapter.running == set()
    answer = await running
    assert answer.result is None and answer.done["done"] is True


async def test_upload_rejects_bad_parts(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(ValueError, match="checksum"):
        await env.host.transcript_part({**transcript_part("t1", 0, b"a"), "sha256": "0" * 64})
    with pytest.raises(ValueError, match="Unknown"):
        await env.host.transcript_part(transcript_part("t1", 1, b"b"))
    await env.host.transcript_part(transcript_part("t2", 0, b"a"))
    with pytest.raises(ValueError, match="order"):
        await env.host.transcript_part(transcript_part("t2", 2, b"c"))
    with pytest.raises(ValueError, match="part too large"):
        await env.host.transcript_part(
            transcript_part("t3", 0, b"x" * (HARNESS_TRANSCRIPT_PART_BYTES + 1))
        )
    monkeypatch.setattr("cognis.executor.harness.host._MAX_TRANSFER_BYTES", 5)
    await env.host.transcript_part(transcript_part("t4", 0, b"123"))
    with pytest.raises(ValueError, match="Transcript too large"):
        await env.host.transcript_part(transcript_part("t4", 1, b"456"))


async def test_upload_expires(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("cognis.executor.harness.host._TRANSFER_SECONDS", 0.05)
    await env.host.transcript_part(transcript_part("t", 0, b"{}\n"))
    await asyncio.sleep(0.3)
    with pytest.raises(ValueError, match="expired"):
        await env.host.transcript_part(transcript_part("t", 1, b"{}\n"))


async def test_leftovers_of_a_crashed_executor_are_removed(env: Env) -> None:
    crashed = env.data_dir / "harness/run/dead"
    crashed.mkdir(parents=True)
    (crashed / "secret").write_text("x")
    crashed.with_suffix(".lock").write_text("")
    await env.session().send(user("a"))
    assert not crashed.exists()


def test_claude_code_never_saves_a_cognis_result_to_a_file() -> None:
    # Above this limit Claude Code replaces a result with a file its model cannot open.
    largest = tool_result_ceiling_chars(sys.maxsize) + untrusted_frame_max_overhead("tool_result")
    assert largest < MCP_RESULT_MAX_CHARS
