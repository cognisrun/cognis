"""The Claude Code adapter with the real binary against a scripted endpoint.

Point ``COGNIS_TEST_CLAUDE_CODE_PATH`` at an unpacked ``claude-agent-sdk`` wheel of the
pinned version (a site-packages directory works). Nothing is downloaded here.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import psutil
import pytest

from cognis.core.context_projection import tool_result_ceiling_chars
from cognis.core.untrusted_content import untrusted_frame_max_overhead
from cognis.executor.config import get_config_paths
from cognis.executor.harness.claude import ClaudeAdapter
from cognis.executor.harness.host import HarnessHost
from cognis.executor.harness.install import CLAUDE_CODE_RELEASE
from cognis.executor.runner import ExecutorConfig, ExecutorRunner
from cognis.providers.llm.harness_contracts import HarnessConfig, HarnessRuntimeConfig
from tests.support.harness import TOOLS, Session, assistant, notice, result, user
from tests.support.scripted_anthropic import (
    ScriptedAnthropic,
    call,
    history_rewrites,
    is_compaction,
    text,
    thinking,
)

_ROOT = Path(
    os.environ.get("COGNIS_TEST_CLAUDE_CODE_PATH")
    or get_config_paths().data_dir / "harness" / "claude_code" / CLAUDE_CODE_RELEASE.version
)
pytestmark = pytest.mark.skipif(
    not (_ROOT / CLAUDE_CODE_RELEASE.binary).is_file(),
    reason="Claude Code is not installed; set COGNIS_TEST_CLAUDE_CODE_PATH",
)

_INVENTED = "No response requested"
_PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="


@pytest.fixture
async def api() -> AsyncIterator[ScriptedAnthropic]:
    async with ScriptedAnthropic() as endpoint:
        yield endpoint


async def _host(data_dir: Path, **settings: Any) -> HarnessHost:
    host = HarnessHost([ClaudeAdapter()], data_dir)
    await host.configure(HarnessRuntimeConfig(claude_code_path=str(_ROOT), **settings))
    return host


@pytest.fixture
async def host(tmp_path: Path) -> AsyncIterator[HarnessHost]:
    host = await _host(tmp_path)
    yield host
    await host.close()
    assert _processes() == []


@pytest.fixture
def session(api: ScriptedAnthropic, host: HarnessHost) -> Session:
    return Session(host, _config(api))


def _config(api: ScriptedAnthropic, **changes: Any) -> HarnessConfig:
    return HarnessConfig(
        **{
            "model": "claude-opus-5-5",
            "system_prompt": "You are synthetic.",
            "tools": TOOLS,
            "base_url": api.url,
            **changes,
        }
    )


def _processes(parent: int | None = None) -> list[psutil.Process]:
    """Live Claude Code processes below ``parent``."""
    return [
        child
        for child in psutil.Process(parent).children(recursive=True)
        if child.status() != psutil.STATUS_ZOMBIE
        and any(CLAUDE_CODE_RELEASE.binary in part for part in child.cmdline())
    ]


def _conversation(api: ScriptedAnthropic) -> list[tuple[str, str]]:
    """The last request as (role, summary) pairs, without the harness's own additions."""
    parts = []
    for message in api.last.messages:
        for block in message["content"]:
            if block["type"] == "text" and not block["text"].startswith("<system-reminder>"):
                parts.append((message["role"], block["text"]))
            elif block["type"] == "tool_use":
                parts.append(("call", block["id"]))
            elif block["type"] == "tool_result":
                content = block["content"]
                shown = content if isinstance(content, str) else content[0].get("text", "image")
                parts.append(("result", f"{block['tool_use_id']}={shown}"))
    return [part for part in parts if part[0] != "system"]


async def test_streams_text_thinking_usage_and_a_complete_transcript(
    api: ScriptedAnthropic, session: Session
) -> None:
    api.reply(thinking("consider"), text("hello there"))
    answer = await session.send(user("hi"))
    assert (answer.reasoning, answer.text) == ("consider", "hello there")
    assert answer.done["finish_reason"] == "stop"
    assert answer.done["usage"]["input_tokens"] == 1000
    assert answer.done["usage"]["output_tokens"] == 10
    written = [e["message"]["content"] for e in session.entries if e["type"] == "assistant"]
    assert [b["type"] for blocks in written for b in blocks] == ["thinking", "text"]
    assert "You are synthetic." in api.last.system
    assert len(api.requests) == 1


async def test_parallel_and_serial_calls_take_results_in_any_order(
    api: ScriptedAnthropic, session: Session
) -> None:
    api.reply(
        call("Read", {"p": "a"}, "toolu_r1"),
        call("Read", {"p": "b"}, "toolu_r2"),
        call("Bash", {"command": "x"}, "toolu_b1"),
        call("Bash", {"command": "y"}, "toolu_b2"),
    )
    answer = await session.send(user("work"))
    assert answer.done["finish_reason"] == "tool_calls"
    assert [c[0] for c in answer.calls] == ["toolu_r1", "toolu_r2", "toolu_b1", "toolu_b2"]
    assert answer.calls[2][1:] == ("Bash", {"command": "x"})
    assert answer.result is not None
    assert answer.result["open_tool_calls"] == [c[0] for c in answer.calls]
    process = _processes()

    answer = await session.send(
        result("toolu_b2", "four"),
        result("toolu_r2", "two"),
        result("toolu_b1", "three", is_error=True),
        result("toolu_r1", "one"),
    )
    assert answer.text == "done"
    results = dict(v.split("=") for role, v in _conversation(api) if role == "result")
    assert results == {
        "toolu_r1": "one",
        "toolu_r2": "two",
        "toolu_b1": "three",
        "toolu_b2": "four",
    }
    assert _processes() == process
    assert len(api.requests) == 2


async def test_notices_and_user_text_arrive_with_results(
    api: ScriptedAnthropic, session: Session
) -> None:
    api.reply(call("Bash", {}, "toolu_1"))
    await session.send(notice("PROMPT-NOTICE"), user("start"))
    assert "PROMPT-NOTICE" in api.last.dump()

    api.reply(call("Bash", {}, "toolu_2"))
    await session.send(result("toolu_1", "r1"), notice("SHORT-NOTICE"))
    assert api.last.dump().count("SHORT-NOTICE") == 1

    long = "L" * 15_000 + "LONG-END"
    await session.send(result("toolu_2", "r2"), notice(long), user("USER-TEXT"))
    sent = api.last.dump()
    assert sent.count("LONG-END") == 1
    assert "L" * 15_000 in sent
    assert sent.count("USER-TEXT") == 1
    # Text that joins tool work must not start a turn of its own.
    await asyncio.sleep(0.5)
    assert len(api.requests) == 3


@pytest.mark.parametrize("with_transcript", [True, False])
async def test_killed_with_an_open_call_and_resumed_elsewhere(
    api: ScriptedAnthropic, session: Session, tmp_path: Path, with_transcript: bool
) -> None:
    await session.send(user("first"))
    api.reply(text("calling"), call("Bash", {"command": "x"}, "toolu_1"))
    await session.send(user("work"))
    (process,) = _processes()
    process.send_signal(signal.SIGKILL)

    other = await _host(tmp_path / "other")
    try:
        session.host, session.epoch = other, 2
        delta = [result("toolu_1", "RESULT"), notice("NOTICE"), user("USER-TEXT")]
        if with_transcript:
            answer = await session.send(*delta, transcript=await session.upload())
        else:
            session.anchor = None
            answer = await session.send(
                user("first"),
                assistant("ok"),
                user("work"),
                assistant("calling", ("toolu_1", "Bash", {"command": "x"})),
                *delta,
            )
        assert answer.text == "done"
        assert [part for part in _conversation(api) if "NOTICE" not in part[1]] == [
            ("user", "first"),
            ("assistant", "ok"),
            ("user", "work"),
            ("assistant", "calling"),
            ("call", "toolu_1"),
            ("result", "toolu_1=RESULT"),
            ("user", "USER-TEXT"),
        ]
        assert api.last.dump().count("NOTICE") == 1
        # A running session sends no such field, and the prompt cache compares bytes.
        assert '"is_error": false' not in api.last.dump()
        await session.send(user("next"))
        assert _INVENTED not in api.last.dump()
        assert _INVENTED not in json.dumps(session.entries)
    finally:
        await other.close()


async def test_resume_with_only_a_result_continues_the_turn(
    api: ScriptedAnthropic, session: Session
) -> None:
    api.reply(call("Bash", {}, "toolu_1"))
    await session.send(user("work"))
    source = await session.upload()
    await session.host.close_session({"harness_session_id": session.session_id, "epoch": 1})
    answer = await session.send(result("toolu_1", "RESULT"), transcript=source)
    assert answer.text == "done"
    assert ("result", "toolu_1=RESULT") in _conversation(api)
    assert _INVENTED not in json.dumps(session.entries)
    assert len(api.requests) == 2


async def test_foreign_assistant_message_reopens_with_native_history(
    api: ScriptedAnthropic, session: Session
) -> None:
    await session.send(user("first"))
    answer = await session.send(
        user("elsewhere"),
        assistant("", ("call.1|x", "Bash", {}), ("call.2|x", "Bash", {})),
        result("call.2|x", "two"),
        result("call.1|x", "one"),
        assistant("FOREIGN"),
        user("back"),
    )
    assert answer.text == "ok"
    assert _conversation(api) == [
        ("user", "first"),
        ("assistant", "ok"),
        ("user", "elsewhere"),
        ("call", "call_1_x"),
        ("call", "call_2_x"),
        ("result", "call_2_x=two"),
        ("result", "call_1_x=one"),
        ("assistant", "FOREIGN"),
        ("user", "back"),
    ]
    await session.send(user("again"))
    assert _conversation(api)[-2:] == [("assistant", "ok"), ("user", "again")]


async def test_changed_prompt_and_tools_apply_to_the_same_conversation(
    api: ScriptedAnthropic, session: Session
) -> None:
    await session.send(user("first"))
    session.config = _config(api, system_prompt="You are changed.", tools=TOOLS[:1])
    await session.send(user("second"))
    assert "You are changed." in api.last.system
    assert "You are synthetic." not in api.last.system
    assert [tool["name"] for tool in api.last.body["tools"]] == ["Bash"]
    assert _conversation(api)[0] == ("user", "first")


async def test_fork_reports_its_own_complete_transcript(
    api: ScriptedAnthropic, session: Session
) -> None:
    await session.send(user("shared"))
    source = await session.upload(fork=True)
    fork = Session(session.host, session.config, anchor=session.anchor)
    await fork.send(user("branch"), transcript=source)
    assert _conversation(api)[0] == ("user", "shared")
    assert fork.native_session_id != session.native_session_id
    assert {e["sessionId"] for e in fork.entries if "sessionId" in e} == {fork.native_session_id}

    resumed = await fork.upload()
    await fork.host.close_session({"harness_session_id": fork.session_id, "epoch": 1})
    await fork.send(user("later"), transcript=resumed)
    assert [p for p in _conversation(api) if p[0] == "user"] == [
        ("user", "shared"),
        ("user", "branch"),
        ("user", "later"),
    ]


async def test_auto_compaction_adds_the_controller_state(
    api: ScriptedAnthropic, session: Session
) -> None:
    session.config = _config(api, context_window=200_000)
    await session.send(user("first"))
    api.input_tokens = 190_000
    api.reply(call("Bash", {}, "toolu_1"))
    await session.send(user("work"))
    state = "S" * 12_000 + "STATE-END"

    api.input_tokens = 1_500
    answer = await session.send(result("toolu_1", "r"), after_compaction=[notice(state)])
    assert answer.text in {"ok", "done"}
    (event,) = answer.events("compaction")
    assert event["trigger"] == "auto"
    assert event["summary"] == api.summary
    assert event["tokens_before"] > 150_000
    assert api.summary in api.last.dump()
    assert "STATE-END" in api.last.dump()
    assert answer.result is not None
    (extra,) = answer.events("usage")
    assert extra["usage"]["input_tokens"] == 1_500

    source = await session.upload()
    await session.host.close_session({"harness_session_id": session.session_id, "epoch": 1})
    await session.send(user("after"), transcript=source)
    assert api.summary in api.last.dump()
    assert _conversation(api)[-1] == ("user", "after")


@pytest.mark.parametrize(
    ("window", "below", "above"),
    # Claude Code takes no window under 100,000 and compacts at 67,000 of that one; the
    # executor lowers the point to 64% of it for a 64,000 window: 51,200.
    [(64_000, 49_000, 53_000), (200_000, 165_000, 169_000)],
)
async def test_auto_compaction_starts_within_the_window(
    api: ScriptedAnthropic, host: HarnessHost, window: int, below: int, above: int
) -> None:
    async def compacts(tokens: int) -> bool:
        session = Session(host, _config(api, context_window=window))
        api.input_tokens = 1_000
        await session.send(user("first"))
        api.input_tokens = tokens
        api.reply(call("Bash", {}, "toolu_1"))
        await session.send(user("work"))
        api.input_tokens = 1_500
        answer = await session.send(result("toolu_1", "r"))
        assert answer.result is not None
        return bool(answer.events("compaction"))

    assert not await compacts(below)
    assert await compacts(above)


async def test_the_largest_cognis_result_reaches_the_model_unchanged(
    api: ScriptedAnthropic, session: Session
) -> None:
    largest = tool_result_ceiling_chars(sys.maxsize) + untrusted_frame_max_overhead("tool_result")
    output = ("line of synthetic tool output\n" * largest)[:largest]
    api.reply(call("Bash", {"command": "x"}, "toolu_1"))
    await session.send(user("work"))

    await session.send(result("toolu_1", output))

    (seen,) = [
        block["content"]
        for message in api.last.messages
        for block in message["content"]
        if block["type"] == "tool_result"
    ]
    assert seen in (output, [text(output)])


async def test_pressure_never_clears_results_before_compaction(
    api: ScriptedAnthropic, session: Session
) -> None:
    # A 200,000 window compacts at 167,000; the history grows toward it first.
    session.config = _config(api, context_window=200_000)
    api.reply(call("Bash", {"command": "1"}, "toolu_1"), input_tokens=20_000)
    await session.send(user("work"))
    for number in range(2, 10):
        api.reply(
            call("Bash", {"command": str(number)}, f"toolu_{number}"),
            input_tokens=min(20_000 * number, 170_000),
        )
        await session.send(result(f"toolu_{number - 1}", f"output {number - 1}\n" * 400))
    api.reply(text("Done."), input_tokens=1_500)

    answer = await session.send(result("toolu_9", "output 9\n" * 400))

    assert answer.text == "Done."
    assert answer.events("compaction")
    # Every answer before the compaction was checked.
    assert [is_compaction(r) for r in api.requests].index(True) >= 9
    assert history_rewrites(api.requests) == []


@pytest.mark.parametrize("live", [True, False])
@pytest.mark.parametrize("delta", [[], [user("PENDING-USER")]])
async def test_manual_compaction(
    api: ScriptedAnthropic, session: Session, live: bool, delta: list[dict[str, Any]]
) -> None:
    await session.send(user("first"))
    anchor, source = session.anchor, None
    if not live:
        source = await session.upload()
        await session.host.close_session({"harness_session_id": session.session_id, "epoch": 1})
    answer = await session.send(
        *delta, compact=True, transcript=source, after_compaction=[notice("STATE")]
    )
    assert answer.text == api.summary
    assert [e["trigger"] for e in answer.events("compaction")] == ["manual"]
    # A compaction that took input has seen more than the old anchor.
    assert (session.anchor == anchor) == (not delta)
    assert len(api.requests) == 2

    await session.send(user("second"))
    # Claude Code keeps a question nobody answered verbatim behind the summary.
    assert api.last.dump().count("PENDING-USER") == len(delta)
    assert api.summary in api.last.dump()
    assert "STATE" in api.last.dump()
    assert _INVENTED not in json.dumps(session.entries)


async def test_compaction_with_a_pending_result(api: ScriptedAnthropic, session: Session) -> None:
    api.reply(call("Bash", {}, "toolu_1"))
    await session.send(user("work"))
    answer = await session.send(result("toolu_1", "PENDING-RESULT"), compact=True)
    assert answer.text == api.summary
    assert "PENDING-RESULT" in api.last.dump()
    assert len(api.requests) == 2


@pytest.mark.parametrize(
    ("status", "category"),
    [(401, "authentication"), (429, "rate_limit"), (529, "provider_5xx")],
)
async def test_provider_errors_send_one_request_and_close(
    api: ScriptedAnthropic, session: Session, status: int, category: str
) -> None:
    await session.send(user("first"))
    api.fail(status, times=3)
    answer = await session.send(user("second"))
    assert answer.result is None
    assert answer.error["code"] == "harness_provider"
    assert answer.error["category"] == category
    assert len(api.requests) == 2
    assert _processes() == []


async def test_credentials_in_a_provider_error_are_removed(
    api: ScriptedAnthropic, session: Session, caplog: pytest.LogCaptureFixture
) -> None:
    other = "sk-proj-synthetic0000000001"
    # The credential lies across the length limit of the message.
    quoted = f"Rejected {other}, {'x' * 440} {session.api_key} tail"
    api.fail(400, message=quoted, times=10)
    answer = await session.send(user("hi"))
    message = answer.error["message"]
    assert "Rejected [REDACTED:secret], xxx" in message
    assert len(message) <= 500
    shown = json.dumps(answer.chunks)
    assert other not in shown and session.api_key[:10] not in shown
    assert "Rejected" not in caplog.text


SCHEMA = {
    "type": "object",
    "properties": {"title": {"type": "string"}},
    "required": ["title"],
    "additionalProperties": False,
}


@pytest.mark.parametrize(
    ("reply", "expected", "open_calls"),
    [
        # Claude Code offers the schema as a tool; its arguments are the answer.
        ([text("Sure"), call("StructuredOutput", {"title": "x"}, "toolu_s")], '{"title": "x"}', []),
        # Without it Claude Code would send another request; the caller decides instead.
        ([text('{"title": "y"}')], '{"title": "y"}', []),
        ([call("Bash", {}, "toolu_1")], "", ["toolu_1"]),
    ],
)
async def test_output_schema(
    api: ScriptedAnthropic,
    session: Session,
    reply: list[dict[str, Any]],
    expected: str,
    open_calls: list[str],
) -> None:
    session.config = _config(api, output_schema=SCHEMA)
    api.reply(*reply)
    answer = await session.send(user("title"), ephemeral=True)
    assert answer.text == expected
    assert answer.result is not None and answer.result["open_tool_calls"] == open_calls
    assert answer.done["finish_reason"] == ("tool_calls" if open_calls else "stop")
    assert len(api.requests) == 1
    assert any(t.get("input_schema") == SCHEMA for t in api.last.body["tools"])


async def test_output_token_limit(api: ScriptedAnthropic, session: Session) -> None:
    session.config = _config(api, max_output_tokens=777)
    await session.send(user("hi"))
    assert api.last.body["max_tokens"] == 777


async def test_ephemeral_exchange_ends_with_open_calls(
    api: ScriptedAnthropic, session: Session
) -> None:
    """A /v1 client runs its tools itself and sends the whole history again."""
    api.reply(call("Bash", {}, "toolu_1"))
    answer = await session.send(user("work"), ephemeral=True, anchor=None)
    assert answer.result is not None and answer.result["open_tool_calls"] == ["toolu_1"]
    assert answer.events("transcript") == []
    assert _processes() == []
    answer = await session.send(
        user("work"),
        assistant("", ("toolu_1", "Bash", {})),
        result("toolu_1", "R1"),
        ephemeral=True,
        anchor=None,
    )
    assert answer.text == "done"
    assert "R1" in api.last.dump()
    assert len(api.requests) == 2


async def test_context_overflow_is_recognised(api: ScriptedAnthropic, session: Session) -> None:
    # Claude Code repeats a rejected request without its beta features first.
    api.fail(400, message="prompt is too long: 300000 tokens > 200000 maximum", times=10)
    answer = await session.send(user("hi"))
    assert answer.error["category"] == "context_overflow"


async def test_subscription_rate_limit_is_reported(
    api: ScriptedAnthropic, session: Session
) -> None:
    session.kind = "subscription_token"
    api.fail(
        429,
        headers={
            "anthropic-ratelimit-unified-status": "rejected",
            "anthropic-ratelimit-unified-reset": "4102444800",
            "anthropic-ratelimit-unified-representative-claim": "five_hour",
        },
    )
    answer = await session.send(user("hi"))
    assert answer.error["category"] == "rate_limit"
    assert answer.error["retry_after_seconds"] > 0
    event = answer.events("rate_limit")[-1]
    assert (event["status"], event["window"]) == ("rejected", "five_hour")
    assert event["resets_at"] == 4102444800
    assert api.last.credential == "bearer:000001"


@pytest.mark.parametrize("stop", ["max_tokens", "refusal"])
async def test_cut_answers_are_handed_over_after_one_request(
    api: ScriptedAnthropic, session: Session, stop: str
) -> None:
    api.reply(text("half"), stop_reason=stop)
    answer = await session.send(user("go"))
    assert answer.text == "half"
    assert answer.done["finish_reason"] == ("length" if stop == "max_tokens" else "stop")
    await asyncio.sleep(0.3)
    assert len(api.requests) == 1
    source = await session.upload()
    await session.send(user("continue"), transcript=source)
    assert _conversation(api) == [("user", "go"), ("assistant", "half"), ("user", "continue")]


async def test_cut_answer_behind_an_auto_compaction(
    api: ScriptedAnthropic, session: Session
) -> None:
    session.config = _config(api, context_window=200_000)
    await session.send(user("first"))
    api.input_tokens = 190_000
    api.reply(call("Bash", {}, "toolu_1"))
    await session.send(user("work"))
    api.input_tokens = 1_500
    api.reply(text("part one"), text("part two"), stop_reason="max_tokens")
    answer = await session.send(result("toolu_1", "RESULT"), after_compaction=[notice("STATE")])
    assert answer.done["finish_reason"] == "length"
    assert answer.result is not None and answer.result["transcript_complete"] is True
    assert len(answer.events("compaction")) == 1
    texts = [
        block.get("text")
        for entry in session.entries
        if entry["type"] == "assistant"
        for block in entry["message"]["content"]
    ]
    assert (texts.count("part one"), texts.count("part two")) == (1, 1)
    results = [e for e in session.entries if "RESULT" in json.dumps(e.get("message"))]
    assert len(results) == 1
    await session.send(user("continue"), transcript=await session.upload())
    assert api.last.dump().count("part one") == 1
    assert "STATE" in api.last.dump()
    assert _conversation(api)[-1] == ("user", "continue")


async def test_process_that_dies_behind_a_complete_answer_does_not_change_it(
    api: ScriptedAnthropic, session: Session
) -> None:
    await session.send(user("first"))
    api.reply(text("whole answer"), linger=asyncio.Event())
    task = asyncio.create_task(session.send(user("go")))
    await asyncio.wait_for(api.streaming.wait(), 20)
    # Claude Code has read all of it and waits for the end of the connection.
    await asyncio.sleep(0.5)
    assert not task.done()
    for process in _processes():
        process.kill()
    answer = await task
    assert (answer.text, answer.done["finish_reason"]) == ("whole answer", "stop")
    assert answer.done["usage"]["completion_tokens"] == 10
    assert _processes() == []
    await session.send(user("next"), transcript=await session.upload())
    assert _conversation(api) == [
        ("user", "first"),
        ("assistant", "ok"),
        ("user", "go"),
        ("assistant", "whole answer"),
        ("user", "next"),
    ]


async def test_native_session_id_cannot_leave_the_private_directory(
    session: Session, tmp_path: Path
) -> None:
    session.anchor, session.entries = "a", [{"type": "user", "uuid": "u"}]
    session.native_session_id = "../../../../outside"
    answer = await session.send(user("a"), transcript=await session.upload())
    assert answer.result is None
    assert list(tmp_path.rglob("outside*")) == []


async def test_unknown_tool_is_handed_over(api: ScriptedAnthropic, session: Session) -> None:
    api.reply(call("Missing", {"a": 1}, "toolu_1"))
    answer = await session.send(user("go"))
    assert answer.calls == [("toolu_1", "Missing", {"a": 1})]
    source = await session.upload()
    await session.send(result("toolu_1", "no such tool", is_error=True), transcript=source)
    assert ("result", "toolu_1=no such tool") in _conversation(api)
    assert len(api.requests) == 2


async def test_interrupt_while_streaming(api: ScriptedAnthropic, session: Session) -> None:
    await session.send(user("first"))
    source = await session.upload()
    api.reply(text("partial answer"), hold=asyncio.Event())
    stream = session.host.stream_complete(session.request(user("second")))
    async for chunk in stream:
        if chunk.get("content"):
            break
    await stream.aclose()
    assert _processes() == []
    await session.send(user("third"), transcript=source)
    assert _conversation(api) == [("user", "first"), ("assistant", "ok"), ("user", "third")]


async def test_close_with_an_open_call(api: ScriptedAnthropic, session: Session) -> None:
    api.reply(call("Bash", {}, "toolu_1"))
    await session.send(user("work"))
    source = await session.upload()
    await session.host.close_session({"harness_session_id": session.session_id, "epoch": 1})
    assert _processes() == []
    # The interrupted call got no result; the user moved on.
    await session.send(user("something else"), transcript=source)
    assert _conversation(api)[-2][0] == "result"
    assert "interrupted" in _conversation(api)[-2][1]
    assert _conversation(api)[-1] == ("user", "something else")


async def test_idle_closing_keeps_an_open_call(api: ScriptedAnthropic, session: Session) -> None:
    # Shorter than the setting allows.
    await session.host.configure(session.host.config.model_copy(update={"idle_seconds": 0.1}))
    api.reply(call("Bash", {}, "toolu_1"))
    await session.send(user("work"))
    async with asyncio.timeout(10):
        while _processes():
            await asyncio.sleep(0.05)
    source = await session.upload()
    answer = await session.send(result("toolu_1", "LATE"), transcript=source)
    assert answer.text == "done"
    assert ("result", "toolu_1=LATE") in _conversation(api)


async def test_newer_epoch_takes_over_a_streaming_answer(
    api: ScriptedAnthropic, session: Session
) -> None:
    await session.send(user("first"))
    source = await session.upload()
    api.reply(text("partial answer"), hold=asyncio.Event())
    old = asyncio.create_task(session.send(user("second")))
    async with asyncio.timeout(10):
        while len(api.requests) < 2:
            await asyncio.sleep(0.05)
    new = await session.send(user("second"), epoch=2, transcript=source)
    assert new.text == "ok"
    assert (await old).error["code"] == "harness_stale_epoch"
    assert len(_processes()) == 1
    assert _conversation(api) == [("user", "first"), ("assistant", "ok"), ("user", "second")]


@pytest.mark.parametrize("streaming", [True, False])
async def test_executor_shutdown_ends_every_process(
    api: ScriptedAnthropic, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, streaming: bool
) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    executor = ExecutorRunner(ExecutorConfig(executor_id="remote", controller_token="t"))
    exchanges = []

    async def serve() -> None:
        setting = {"claude_code_path": str(_ROOT)}
        await executor._handle_configure(
            SimpleNamespace(send=AsyncMock()), None, {"config": {"harness_runtime": setting}}
        )
        assert executor._harness_host is not None
        session = Session(executor._harness_host, _config(api))
        if streaming:
            api.reply(text("partial answer"), hold=asyncio.Event())
        else:
            api.reply(call("Bash", {}, "toolu_1"))
        exchanges.append(asyncio.create_task(session.send(user("work"))))
        while not api.requests:
            await asyncio.sleep(0.05)
        if not streaming:
            await exchanges[0]
        assert len(_processes()) == 1
        executor.stop()

    monkeypatch.setattr(executor, "_connect_and_serve", serve)
    await asyncio.wait_for(executor.run(), 60)
    assert _processes() == []
    assert (await exchanges[0]).result is None or not streaming
    assert list((tmp_path / "data").rglob("harness/run/*")) == []


async def test_two_credentials_side_by_side(api: ScriptedAnthropic, host: HarnessHost) -> None:
    first = Session(host, _config(api), api_key="synthetic-key-aaaaaa")
    second = Session(host, _config(api), api_key="synthetic-key-bbbbbb", kind="subscription_token")
    await asyncio.gather(first.send(user("ONE")), second.send(user("TWO")))
    seen = {
        request.credential: "ONE" if "ONE" in request.dump() else "TWO" for request in api.requests
    }
    assert seen == {"api_key:aaaaaa": "ONE", "bearer:bbbbbb": "TWO"}
    assert len(_processes()) == 2


async def test_environment_and_disk_do_not_leak(
    api: ScriptedAnthropic,
    session: Session,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("COGNIS_SYNTHETIC_SECRET", "must-not-leak")
    await session.send(user("hi"))
    (process,) = _processes()
    environment = process.environ()
    assert "COGNIS_SYNTHETIC_SECRET" not in environment
    assert environment["ANTHROPIC_API_KEY"] == session.api_key
    assert session.api_key not in " ".join(process.cmdline())
    assert not any(
        session.api_key.encode() in path.read_bytes()
        for path in tmp_path.rglob("*")
        if path.is_file()
    )


async def test_image_result_reaches_the_model(api: ScriptedAnthropic, session: Session) -> None:
    api.reply(call("Read", {}, "toolu_1"))
    await session.send(user("look"))
    await session.send(result("toolu_1", type="image", media_type="image/png", data_base64=_PNG))
    images = [
        block
        for message in api.last.messages
        for part in message["content"]
        if part["type"] == "tool_result"
        for block in part["content"]
        if block["type"] == "image"
    ]
    assert images[0]["source"]["data"] == _PNG


async def test_slash_commands_and_mentions_are_plain_text(
    api: ScriptedAnthropic, session: Session
) -> None:
    for prompt in ("/compact", "@/etc/hostname", "!ls"):
        await session.send(user(prompt))
        assert _conversation(api)[-1] == ("user", prompt)


@pytest.mark.parametrize("streaming", [False, True])
async def test_no_orphan_after_the_executor_is_killed(
    api: ScriptedAnthropic, tmp_path: Path, streaming: bool
) -> None:
    if streaming:
        api.reply(text("partial answer"), hold=asyncio.Event())
    else:
        api.reply(call("Bash", {}, "toolu_1"))
    executor = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        "import asyncio, sys\n"
        "from pathlib import Path\n"
        "from tests.unit import test_harness_claude as t\n"
        "class Api: url = sys.argv[1]\n"
        "async def main():\n"
        "    host = await t._host(Path(sys.argv[2]))\n"
        "    session = t.Session(host, t._config(Api))\n"
        "    async for chunk in host.stream_complete(session.request(t.user('go'))):\n"
        "        if chunk.get('content') or chunk.get('done'): print('ready', flush=True)\n"
        "    await asyncio.sleep(60)\n"
        "asyncio.run(main())\n",
        api.url,
        str(tmp_path),
        stdout=asyncio.subprocess.PIPE,
        env={**os.environ, "COGNIS_TEST_CLAUDE_CODE_PATH": str(_ROOT)},
    )
    assert executor.stdout is not None
    assert await asyncio.wait_for(executor.stdout.readline(), 30) == b"ready\n"
    (process,) = _processes(executor.pid)
    executor.kill()
    await executor.wait()
    async with asyncio.timeout(5):
        while process.is_running() and process.status() != psutil.STATUS_ZOMBIE:
            await asyncio.sleep(0.05)
