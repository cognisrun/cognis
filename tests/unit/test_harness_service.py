"""Exchanges of the harness service with real executors and a fake harness.

The fake keeps no conversation: what it gets is what Claude Code would get. The real
binary takes over in ``test_harness_chat.py``.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest

from cognis.executor.harness.adapter import HarnessProviderError
from cognis.executor.harness.install import HarnessError
from cognis.providers.llm.errors import LLMStreamProviderError, MidStreamErrorCategory
from cognis.providers.llm.harness.sessions import (
    HarnessSessionStore,
    HarnessTranscriptUnavailable,
    StaleHarnessEpoch,
)
from cognis.providers.llm.harness_contracts import (
    HarnessErrorCode,
    HarnessRateLimitEvent,
    HarnessUsageEvent,
)
from cognis.providers.llm.recovery import InferenceUnavailable
from tests.support.harness_stack import MODEL, SESSION, Answer, Executor, Stack, collect
from tests.unit.test_agent_hooks import factory  # noqa: F401
from tests.unit.test_harness_host import FakeAdapter, FakeSession

pytestmark = pytest.mark.asyncio

SYSTEM = {"role": "system", "content": "prompt"}


def user(text: str) -> dict[str, Any]:
    return {"role": "user", "content": text}


def said(answer: Answer, text: str = "partial") -> dict[str, Any]:
    """The assistant message the loop builds of an answer."""
    message = {"role": "assistant", "content": text}
    if answer.response_id is not None:
        message["harness_response_id"] = answer.response_id
    return message


class Env:
    def __init__(self, stack: Stack, installed: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.stack = stack
        self.installed = installed
        self.monkeypatch = monkeypatch
        self.adapters: list[FakeAdapter] = []
        self.a = stack.controller("controller-a")
        self.b = stack.controller("controller-b")

    async def executor(self, executor_id: str, controller: Any = None, **row: Any) -> Executor:
        adapter = FakeAdapter()
        # Answers of different executors stay distinguishable.
        adapter.count = 100 * len(self.adapters)
        self.adapters.append(adapter)
        self.monkeypatch.setattr("cognis.executor.harness.claude.ClaudeAdapter", lambda: adapter)
        return await self.stack.executor(controller or self.a, self.installed, executor_id, **row)

    def on_exchange(
        self,
        *,
        before: Callable[[Any], Any] = lambda sink: None,
        after: Callable[[Any], Any] = lambda outcome: outcome,
    ) -> None:
        """Add to what the fake harness reports in every exchange."""
        exchange = FakeSession.exchange

        async def wrapped(session: FakeSession, turn: Any, sink: Any) -> Any:
            before(sink)
            return after(await exchange(session, turn, sink))

        self.monkeypatch.setattr(FakeSession, "exchange", wrapped)

    def stream(self, *messages: dict[str, Any], controller: Any = None, **options: Any) -> Any:
        """Send one request of the chat, as the agent loop does."""
        options = {
            "model": MODEL,
            "provider_id": "claude",
            "acting_user_email": "owner@hooks.test",
            "cognis_session_id": SESSION,
            "cognis_harness_after_compaction": [],
            **options,
        }
        options = {key: value for key, value in options.items() if value is not None}
        return (controller or self.a).llm.stream_generate([SYSTEM, *messages], **options)

    async def send(self, *messages: dict[str, Any], **options: Any) -> Answer:
        return await collect(self.stream(*messages, **options))


@pytest.fixture
async def env(
    factory: Any,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    usage_capture: Any,
) -> AsyncIterator[Env]:
    installed = tmp_path / "installed"
    (installed / "fake").mkdir(parents=True)
    (installed / "fake/run").touch(mode=0o755)
    (installed / "fake/_cli_version.py").write_text('__cli_version__ = "2.4.0"\n')
    stack = Stack(factory, tmp_path, usage_capture)
    await stack.provider()
    env = Env(stack, installed, monkeypatch)
    yield env
    await stack.close()
    assert all(adapter.running == set() for adapter in env.adapters)


def sent(exchange: dict[str, Any]) -> list[tuple[str, str]]:
    """The delta of an exchange as (role, text) pairs."""
    return [
        (message["role"], "".join(block.get("text", "") for block in message["content"]))
        for message in exchange["delta"]
    ]


async def test_controllers_take_turns_in_one_live_session(env: Env) -> None:
    executor = await env.executor("exec-1")
    one = await env.send(user("one"))
    assert (one.text, one.response_id) == ("partial", "response-1")
    two = await env.send(user("one"), said(one), user("two"), controller=env.b)
    three = await env.send(
        user("one"), said(one), user("two"), said(two), {"role": "developer", "content": "note"}
    )
    assert three.response_id == "response-3"
    exchanges = executor.exchanges()
    assert [sent(exchange) for exchange in exchanges] == [
        [("user", "one")],
        [("user", "two")],
        [("notice", "note")],
    ]
    assert [exchange["anchor"] for exchange in exchanges] == [None, "response-1", "response-2"]
    assert [exchange["epoch"] for exchange in exchanges] == [1, 2, 3]
    assert len(env.adapters[0].sessions) == 1
    assert executor.uploads() == 0
    config = exchanges[0]["config"]
    assert (config["system_prompt"], config["model"]) == ("prompt", MODEL)


@pytest.mark.parametrize("forwarded", [False, True], ids=["own-executor", "forwarded"])
async def test_a_failed_answer_is_booked(
    env: Env, usage_events: list[Any], forwarded: bool
) -> None:
    await env.executor("exec-1")

    def billed(sink: Any) -> None:
        sink.request_sent()
        sink.observe({"type": "message_start", "message": {"usage": {"input_tokens": 900}}})

    async def refused() -> None:
        # Later than the first output, so the usage travels with the failure.
        await asyncio.sleep(0.2)
        raise HarnessProviderError(
            "Refused after reading", category=MidStreamErrorCategory.INVALID_REQUEST
        )

    env.on_exchange(before=billed)
    env.adapters[0].answer = refused
    with pytest.raises(LLMStreamProviderError, match="Refused after reading"):
        await env.send(user("one"), controller=env.b if forwarded else env.a)
    # The provider read the prompt before it failed, so the attempt costs money.
    (booked,) = [event for event in usage_events if event.kind == "attempt_finalized"]
    assert booked.usage.input_tokens.value == 900


async def test_a_compaction_of_the_harness_is_booked_on_its_own(
    env: Env, usage_events: list[Any]
) -> None:
    await env.executor("exec-1")

    def billed(sink: Any) -> None:
        sink.request_sent()
        sink.observe({"type": "message_start", "message": {"usage": {"input_tokens": 900}}})
        sink.event(HarnessUsageEvent(usage={"input_tokens": 700, "output_tokens": 30}))

    env.on_exchange(before=billed)
    answer = await env.send(user("one"))
    answered, compacted = [event for event in usage_events if event.kind == "attempt_finalized"]
    assert answered.usage.input_tokens.value == 900
    assert (compacted.usage.input_tokens.value, compacted.usage.output_tokens.value) == (700, 30)
    # A record of the same request, but neither a retry nor a fallback of the answer.
    assert compacted.context.trace.request_id == answered.context.trace.request_id
    assert compacted.context.trace.retry_of_attempt_id is None
    assert compacted.context.trace.fallback_from_attempt_id is None
    assert answered.outcome == compacted.outcome == "success"
    assert answer.chunks[-1]["usage"] == {"prompt_tokens": 1}


@pytest.mark.parametrize("known_part", [True, False], ids=["stored", "part-missing"])
async def test_a_lost_executor_is_replaced(env: Env, known_part: bool) -> None:
    first = await env.executor("exec-1")
    await env.executor("exec-2")
    one = await env.send(user("one"))
    assert len(first.exchanges()) == 1
    await first.stop()
    await env.a.websocket.refresh_cluster_directory()
    if not known_part:
        for path in (env.stack.directory / "objects").rglob("*"):
            if path.is_file():
                path.unlink()

    two = await env.send(user("one"), said(one), user("two"))

    second = env.stack.executors[1]
    (exchange,) = second.exchanges()
    session = env.adapters[1].sessions[-1]
    if known_part:
        assert sent(exchange) == [("user", "two")]
        assert exchange["anchor"] == "response-1"
        assert session.spec.native_session_id == "native-new"
    else:
        assert exchange["anchor"] is None
        assert sent(exchange) == [("user", "one"), ("assistant", "partial"), ("user", "two")]
        assert session.spec.native_session_id is None
    row = await env.stack.row()
    assert row is not None and (row.executor_id, row.anchor) == ("exec-2", two.response_id)


async def test_a_restarted_executor_gets_the_transcript(env: Env) -> None:
    executor = await env.executor("exec-1")
    one = await env.send(user("one"))
    await executor.host._discard_all()
    adapter = env.adapters[0]

    await env.send(user("one"), said(one), user("two"))

    assert [exchange["transcript"] is None for exchange in executor.exchanges()] == [
        True,
        True,
        False,
    ]
    assert [sent(exchange) for exchange in executor.exchanges()[1:]] == [[("user", "two")]] * 2
    assert len(adapter.sessions) == 2


@pytest.mark.parametrize(
    ("codes", "message"),
    [
        (
            [HarnessErrorCode.NOT_INSTALLED, HarnessErrorCode.INSTALLING],
            "Claude Code is still being installed on the executor. Try again in a few minutes.",
        ),
        (
            [HarnessErrorCode.CAPACITY, HarnessErrorCode.CAPACITY],
            "Every Claude Code session on the executor is busy. Try again later.",
        ),
        ([], "No connected executor can run Claude Code."),
    ],
)
async def test_without_an_executor_the_message_says_why(
    env: Env, codes: list[HarnessErrorCode], message: str
) -> None:
    for index, code in enumerate(codes):
        executor = await env.executor(f"exec-{index}")
        _refuse(env, executor, code)
    with pytest.raises(InferenceUnavailable) as error:
        await env.send(user("one"), max_retries=3)
    assert str(error.value) == message
    assert error.value.payload["message"] == message
    # Asking each executor once is not a retry.
    assert [len(executor.exchanges()) for executor in env.stack.executors] == [1] * len(codes)


def _refuse(env: Env, executor: Executor, code: HarnessErrorCode) -> None:
    async def refuse(*_: Any, **__: Any) -> Any:
        raise HarnessError(code, "refused")

    env.monkeypatch.setattr(executor.host, "_acquire", refuse)


async def test_a_full_executor_is_skipped(env: Env) -> None:
    first = await env.executor("exec-1")
    second = await env.executor("exec-2")
    _refuse(env, first, HarnessErrorCode.CAPACITY)
    assert (await env.send(user("one"))).text == "partial"
    assert (len(first.exchanges()), len(second.exchanges())) == (1, 1)


async def test_a_replaced_owner_does_not_fall_back_to_another_executor(env: Env) -> None:
    first = await env.executor("exec-1")
    second = await env.executor("exec-2")
    one = await env.send(user("one"))
    _refuse(env, first, HarnessErrorCode.CAPACITY)
    claim = HarnessSessionStore.claim
    newer: list[Answer] = []
    replaced = False

    async def replaced_while_waiting(store: HarnessSessionStore, *args: Any, **kwargs: Any) -> Any:
        nonlocal replaced
        if kwargs["executor_id"] == "exec-2" and not replaced:
            # While this controller waited on the full executor, another one took over
            # and answered on the next executor.
            replaced = True
            newer.append(await env.send(user("one"), said(one), user("two"), controller=env.b))
        return await claim(store, *args, **kwargs)

    env.monkeypatch.setattr(HarnessSessionStore, "claim", replaced_while_waiting)
    with pytest.raises(LLMStreamProviderError, match="took over"):
        await asyncio.wait_for(env.send(user("one"), said(one), user("two"), max_retries=3), 60)

    row = await env.stack.row()
    assert row is not None and (row.anchor, row.epoch) == (newer[0].response_id, 4)
    # Only the new owner answered on the next executor.
    assert [exchange["epoch"] for exchange in second.exchanges()] == [4]


async def test_another_version_rebuilds_the_session(env: Env) -> None:
    executor = await env.executor("exec-1")
    one = await env.send(user("one"))
    await executor.host._discard_all()
    async with env.stack.factory() as db:
        row = await env.stack.row()
        assert row is not None
        row.native_version = "1.0.0"
        await db.merge(row)
        await db.commit()
    await env.send(user("one"), said(one), user("two"))
    exchange = executor.exchanges()[-1]
    assert sent(exchange) == [("user", "one"), ("assistant", "partial"), ("user", "two")]


async def test_a_changed_credential_starts_a_new_session(env: Env) -> None:
    executor = await env.executor("exec-1")
    one = await env.send(user("one"))
    env.stack.secrets["claude"] = "synthetic-key-000002"
    await env.send(user("one"), said(one), user("two"))
    old, new = executor.exchanges()
    assert old["credential_fingerprint"] != new["credential_fingerprint"]
    assert not env.adapters[0].sessions[0].alive
    assert new["anchor"] is None
    assert sent(new) == [("user", "one"), ("assistant", "partial"), ("user", "two")]
    row = await env.stack.row()
    assert row is not None and "synthetic-key" not in str(vars(row))


async def test_an_unknown_history_rebuilds(env: Env) -> None:
    """A retry or an edit can leave the stored answer out of the conversation."""
    executor = await env.executor("exec-1")
    await env.send(user("one"))
    await env.send(user("one again"))
    second = executor.exchanges()[-1]
    assert second["anchor"] is None and sent(second) == [("user", "one again")]
    assert env.adapters[0].sessions[-1].spec.native_session_id is None


async def test_takeover_in_the_middle_of_an_answer(env: Env) -> None:
    executor = await env.executor("exec-1")
    adapter = env.adapters[0]
    one = await env.send(user("one"))
    started = asyncio.Event()

    async def forever() -> None:
        started.set()
        await asyncio.Event().wait()

    adapter.answer = forever
    loser = asyncio.create_task(env.send(user("one"), said(one), user("two"), max_retries=3))
    await asyncio.wait_for(started.wait(), 10)
    adapter.answer = adapter._at_once

    winner = await env.send(user("one"), said(one), user("two"), controller=env.b)

    with pytest.raises(LLMStreamProviderError, match="took over"):
        await asyncio.wait_for(loser, 10)
    assert winner.text == "partial"
    # The loser did not take the session back.
    # The live session ended with its answer, so the winner asked again with the transcript.
    assert [exchange["epoch"] for exchange in executor.exchanges()] == [1, 2, 3, 3]
    row = await env.stack.row()
    assert row is not None and (row.anchor, row.epoch) == (winner.response_id, 3)


async def test_a_replaced_owner_does_not_take_the_session_back(
    env: Env, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = await env.executor("exec-1")
    await env.executor("exec-2")
    one = await env.send(user("one"))
    await first.stop()
    for controller in (env.a, env.b):
        await controller.websocket.refresh_cluster_directory()
    read_parts = HarnessSessionStore.read_parts
    newer: list[Answer] = []
    reads = 0

    async def replaced_while_reading(store: HarnessSessionStore, record: Any) -> Any:
        nonlocal reads
        reads += 1
        if reads == 1:
            # Another controller takes over and answers; its commit replaces what
            # this upload was about to read.
            newer.append(await env.send(user("one"), said(one), user("two"), controller=env.b))
            raise HarnessTranscriptUnavailable("the part was replaced")
        async for part in read_parts(store, record):
            yield part

    monkeypatch.setattr(HarnessSessionStore, "read_parts", replaced_while_reading)
    with pytest.raises(LLMStreamProviderError, match="took over"):
        await asyncio.wait_for(env.send(user("one"), said(one), user("two"), max_retries=3), 60)

    row = await env.stack.row()
    assert row is not None and (row.anchor, row.epoch) == (newer[0].response_id, 3)
    # Every exchange on the new executor is the new owner's.
    assert {exchange["epoch"] for exchange in env.stack.executors[1].exchanges()} == {3}


async def test_a_stalled_answer_is_interrupted_on_the_executor(env: Env) -> None:
    await env.executor("exec-1")
    adapter = env.adapters[0]
    env.monkeypatch.setenv("COGNIS_EXECUTOR_INFERENCE_CHUNK_TIMEOUT_SECONDS", "1")

    async def stalled() -> None:
        await asyncio.Event().wait()

    adapter.answer = stalled
    with pytest.raises(LLMStreamProviderError, match="timed out"):
        await asyncio.wait_for(env.send(user("one")), 30)
    # The controller gave up waiting, so the executor must stop answering too.
    assert adapter.sessions[0].interrupted


async def test_stop_interrupts_the_harness(env: Env) -> None:
    await env.executor("exec-1")
    adapter = env.adapters[0]

    async def forever() -> None:
        await asyncio.Event().wait()

    adapter.answer = forever
    stream = env.stream(user("one"))
    async for chunk in stream:
        if (chunk["choices"][0]["delta"]).get("content"):
            break
    await asyncio.wait_for(stream.aclose(), 10)
    assert not adapter.sessions[0].alive
    assert adapter.running == set()
    row = await env.stack.row()
    assert row is not None and row.anchor is None

    adapter.answer = adapter._at_once
    assert (await env.send(user("one"), user("two"))).text == "partial"


@pytest.mark.parametrize("step", ["claim", "commit", "commit-and-invalidate", "read"])
async def test_a_storage_failure(env: Env, monkeypatch: pytest.MonkeyPatch, step: str) -> None:
    executor = await env.executor("exec-1")
    one = await env.send(user("one"))

    async def broken(*_: Any, **__: Any) -> Any:
        raise OSError("storage is down")

    with monkeypatch.context() as patch:
        if step == "claim":
            patch.setattr(HarnessSessionStore, "claim", broken)
            with pytest.raises(LLMStreamProviderError, match="storage is down"):
                await env.send(user("one"), said(one), user("two"))
            assert len(executor.exchanges()) == 1
            return
        if step == "read":
            await executor.host._discard_all()
            for path in (env.stack.directory / "objects").rglob("*"):
                if path.is_file():
                    path.write_bytes(b"damaged")
        else:
            patch.setattr(HarnessSessionStore, "commit", broken)
            if step == "commit-and-invalidate":
                patch.setattr(HarnessSessionStore, "invalidate", broken)
        two = await env.send(user("one"), said(one), user("two"))
    # The answer arrives although it could not be stored.
    assert two.text == "partial"
    three = await env.send(user("one"), said(one), user("two"), said(two), user("three"))
    assert three.text == "partial"
    history = [("user", "one"), ("assistant", "partial"), ("user", "two"), ("assistant", "partial")]
    last = executor.exchanges()[-1]
    if step == "read":
        assert sent(last) == [("user", "three")]
        assert sent(executor.exchanges()[-2]) == history[:3]
    elif step == "commit":
        assert last["anchor"] is None and sent(last) == [*history, ("user", "three")]
    else:
        # The row is still valid at the first answer.
        assert last["anchor"] == one.response_id
        assert sent(last) == [*history[2:], ("user", "three")]


async def test_a_stale_commit_fails_the_answer(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    executor = await env.executor("exec-1")

    async def stale(*_: Any, **__: Any) -> Any:
        raise StaleHarnessEpoch("newer owner")

    monkeypatch.setattr(HarnessSessionStore, "commit", stale)
    with pytest.raises(LLMStreamProviderError, match="took over"):
        await env.send(user("one"), max_retries=3)
    assert len(executor.exchanges()) == 1


@pytest.mark.parametrize("storage", ["works", "fails"])
async def test_context_overflow_rebuilds_the_next_request(
    env: Env, monkeypatch: pytest.MonkeyPatch, storage: str
) -> None:
    executor = await env.executor("exec-1")
    adapter = env.adapters[0]
    one = await env.send(user("one"))

    async def overflow() -> None:
        raise HarnessProviderError(
            "Prompt is too long", category=MidStreamErrorCategory.CONTEXT_OVERFLOW
        )

    async def broken(*_: Any, **__: Any) -> Any:
        raise OSError("storage is down")

    adapter.answer = overflow
    with monkeypatch.context() as patch:
        if storage == "fails":
            patch.setattr(HarnessSessionStore, "invalidate", broken)
        with pytest.raises(LLMStreamProviderError, match="too long") as error:
            await env.send(user("one"), said(one), user("two"))
    # The agent loop compacts on this category, whatever became of the stored session.
    assert error.value.payload["category"] == "context_overflow"
    if storage == "fails":
        return
    adapter.answer = adapter._at_once
    await env.send(user("summary"))
    last = executor.exchanges()[-1]
    assert last["anchor"] is None and sent(last) == [("user", "summary")]


async def test_requests_beside_the_chat_leave_its_session_alone(env: Env) -> None:
    executor = await env.executor("exec-1")
    one = await env.send(user("one"))
    before = await env.stack.row()
    title = await env.send(user("title"), cognis_harness_after_compaction=None)
    whole = await env.a.llm.generate(
        [SYSTEM, user("judge")],
        model=MODEL,
        provider_id="claude",
        acting_user_email="owner@hooks.test",
        cognis_session_id=SESSION,
    )
    assert title.text == "partial"
    assert "harness" not in title.chunks[-1]
    assert whole["choices"][0]["message"]["content"] == "partial"
    assert whole["choices"][0]["finish_reason"] == "stop"
    after = await env.stack.row()
    assert before is not None and after is not None
    assert (before.epoch, before.anchor) == (after.epoch, after.anchor)
    ephemeral = executor.exchanges()[1:]
    assert [exchange["ephemeral"] for exchange in ephemeral] == [True, True]
    assert len({exchange["harness_session_id"] for exchange in executor.exchanges()}) == 3
    await env.send(user("one"), said(one), user("two"))
    assert sent(executor.exchanges()[-1]) == [("user", "two")]


async def test_rebind_moves_the_live_session(env: Env) -> None:
    from cognis.store.models import Session

    executor = await env.executor("exec-1")
    one = await env.send(user("one"))
    async with env.stack.factory() as db:
        db.add(
            Session(
                session_id="session-next",
                conversation_id="conv-hooks",
                agent_id="agent-hooks",
                user_email="owner@hooks.test",
            )
        )
        await db.commit()
    await env.b.llm.rebind_harness_session(SESSION, "session-next")
    await env.send(said(one), user("two"), cognis_session_id="session-next")
    first, second = executor.exchanges()
    assert first["harness_session_id"] == second["harness_session_id"]
    assert sent(second) == [("user", "two")]
    # Nothing to move is not an error.
    await env.a.llm.rebind_harness_session(SESSION, "session-next")


async def test_rate_limits_reach_the_account_quota(env: Env) -> None:
    await env.executor("exec-1")
    env.on_exchange(
        before=lambda sink: sink.event(
            HarnessRateLimitEvent(
                status="allowed_warning",
                window="five_hour",
                utilization=0.8,
                resets_at=1_900_000_000,
            )
        )
    )
    await env.send(user("one"))
    usage = await env.a.llm.get_provider_usage("claude")
    assert usage["ok"] is True
    assert usage["primary"]["used_percent"] == pytest.approx(80)
    assert usage["primary"]["window_duration_mins"] == 300
    assert usage["primary"]["resets_at"].startswith("2030-03-17")


async def test_quota_windows_belong_to_one_account(env: Env) -> None:
    await env.executor("exec-1")
    reports = [("five_hour", 0.8), ("seven_day", 0.3)]

    def report(sink: Any) -> None:
        window, utilization = reports.pop(0)
        sink.event(
            HarnessRateLimitEvent(
                status="allowed", window=window, utilization=utilization, resets_at=1_900_000_000
            )
        )

    env.on_exchange(before=report)
    await env.send(user("one"))
    env.stack.secrets["claude"] = "synthetic-key-000002"
    # Nothing is known of the new account yet.
    assert (await env.a.llm.get_provider_usage("claude"))["ok"] is False
    await env.send(user("two"))
    usage = await env.a.llm.get_provider_usage("claude")
    assert usage["primary"] is None
    assert usage["secondary"]["used_percent"] == pytest.approx(30)
