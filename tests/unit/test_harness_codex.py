"""The Codex adapter with the real app-server against a scripted endpoint.

Point ``COGNIS_TEST_CODEX_PATH`` at a directory with the unpacked ``codex-app-server`` of
the pinned version, under the name it has in the release archive. Nothing is downloaded
here.
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import signal
import sys
import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import psutil
import pytest

from cognis.executor.config import get_config_paths
from cognis.executor.harness.codex import CodexAdapter
from cognis.executor.harness.codex_process import CodexProcess, CodexRequestError
from cognis.executor.harness.host import HarnessHost
from cognis.executor.harness.install import CODEX_RELEASE, platform_key
from cognis.executor.harness.messages import HOST_NOTE
from cognis.providers.llm.harness_contracts import (
    HarnessConfig,
    HarnessKind,
    HarnessRuntimeConfig,
    HarnessTool,
)
from tests.support.harness import TOOLS, Session, assistant, notice, result, user
from tests.support.scripted_responses import Request, ScriptedResponses, call, reasoning, text

_ROOT = Path(
    os.environ.get("COGNIS_TEST_CODEX_PATH")
    or get_config_paths().data_dir / "harness" / "codex_cli" / CODEX_RELEASE.version
)
_ARCHIVE = CODEX_RELEASE.wheels.get(platform_key() or "")
_BINARY = (_ARCHIVE.binary if _ARCHIVE else None) or CODEX_RELEASE.binary
pytestmark = pytest.mark.skipif(
    not (_ROOT / _BINARY).is_file(),
    reason="Codex is not installed; set COGNIS_TEST_CODEX_PATH",
)

_PROMPT = "You are synthetic."
_PNG = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="


@pytest.fixture
async def api() -> AsyncIterator[ScriptedResponses]:
    async with ScriptedResponses() as endpoint:
        yield endpoint
        # With a ChatGPT token Codex also reads the list of models.
        subscription = any("chatgpt-account-id" in r.headers for r in endpoint.requests)
        assert set(endpoint.others) <= ({"GET /v1/models"} if subscription else set())


@pytest.fixture(autouse=True)
def _no_internet(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep Codex away from every host but the endpoint."""
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
        monkeypatch.setenv(name, "http://127.0.0.1:9")
    for name in ("NO_PROXY", "no_proxy"):
        monkeypatch.setenv(name, "127.0.0.1")


async def _host(data_dir: Path, **settings: Any) -> HarnessHost:
    host = HarnessHost([CodexAdapter()], data_dir)
    await host.configure(HarnessRuntimeConfig(codex_path=str(_ROOT), **settings))
    return host


@pytest.fixture
async def host(tmp_path: Path) -> AsyncIterator[HarnessHost]:
    host = await _host(tmp_path)
    yield host
    await host.close()
    assert _processes() == []


@pytest.fixture
def session(api: ScriptedResponses, host: HarnessHost) -> Session:
    return _session(host, _config(api))


def _session(host: HarnessHost, config: HarnessConfig, **values: Any) -> Session:
    return Session(host, config, harness=HarnessKind.CODEX, **values)


def _config(api: ScriptedResponses, **changes: Any) -> HarnessConfig:
    return HarnessConfig(
        **{
            "model": "gpt-5.5",
            "system_prompt": _PROMPT,
            "tools": TOOLS,
            "base_url": api.url,
            **changes,
        }
    )


def _processes(parent: int | None = None) -> list[psutil.Process]:
    """Live app-servers below ``parent``."""
    return [
        child
        for child in psutil.Process(parent).children(recursive=True)
        if child.status() != psutil.STATUS_ZOMBIE
        and any("codex-app-server" in part for part in child.cmdline()[:1])
    ]


def _conversation(request: Request) -> list[tuple[str, str]]:
    """The input behind the prompt as (role, summary) pairs."""
    prompt, *items = request.input
    assert (prompt["role"], _shown(prompt["content"])) == ("developer", f"{_PROMPT}\n\n{HOST_NOTE}")
    parts = []
    for item in items:
        if item["type"] == "message":
            parts.append((item["role"], _shown(item["content"])))
        elif item["type"] == "function_call":
            parts.append(("call", item["call_id"]))
        elif item["type"] == "function_call_output":
            parts.append(("result", f"{item['call_id']}={_shown(item['output'])}"))
        else:
            parts.append((item["type"], item.get("encrypted_content")))
    return parts


def _shown(content: str | list[dict[str, Any]]) -> str:
    if isinstance(content, str):
        return content
    return "".join(part.get("text", "<image>") for part in content)


async def _close(session: Session) -> None:
    await session.host.close_session(
        {"harness_session_id": session.session_id, "epoch": session.epoch}
    )


async def test_streams_text_reasoning_usage_and_a_transcript(
    api: ScriptedResponses, session: Session
) -> None:
    api.cached_tokens = 400
    api.reply(reasoning("consider"), text("hello there"))
    answer = await session.send(user("hi"))
    assert (answer.reasoning, answer.text) == ("consider", "hello there")
    assert answer.done["finish_reason"] == "stop"
    usage = answer.done["usage"]
    assert (usage["prompt_tokens"], usage["completion_tokens"]) == (1000, 10)
    assert usage["cached_tokens"] == 400
    written = [e["item"]["type"] for e in session.entries if e["type"] == "item"]
    assert written == ["message", "reasoning", "message"]
    assert len(api.requests) == 1


async def test_only_our_prompt_and_tools_are_sent(api: ScriptedResponses, session: Session) -> None:
    """What Codex adds and cannot be turned off is listed here."""
    session.config = _config(api, effort="high")
    await session.send(user("hi"))
    body = api.last.body
    assert _conversation(api.last) == [("user", "hi")]
    assert [(tool["type"], tool["name"]) for tool in body["tools"]] == [
        ("function", "Bash"),
        ("function", "Read"),
    ]
    assert body["reasoning"] == {"effort": "high", "summary": "auto"}
    added = body.keys() - {"input", "tools", "model", "reasoning", "stream"}
    assert added == {
        "client_metadata",
        "include",
        "parallel_tool_calls",
        "prompt_cache_key",
        "store",
        "text",
        "tool_choice",
    }
    assert body["include"] == ["reasoning.encrypted_content"]
    assert (body["store"], body["tool_choice"], body["parallel_tool_calls"]) == (
        False,
        "auto",
        True,
    )
    # The model catalog of Codex asks for short answers.
    assert body["text"] == {"verbosity": "low"}


async def test_requests_of_a_live_thread_extend_each_other(
    api: ScriptedResponses, session: Session
) -> None:
    api.reply(reasoning("a", "ENC-1"), text("t"), call("Bash", '{"command":  "\\u0061"}', "c1"))
    await session.send(notice("NOTE-1"), user("one"))
    api.reply(reasoning("b", "ENC-2"), call("Bash", {}, "c2"), call("Read", {}, "c3"))
    await session.send(result("c1", "r1"), notice("NOTE-2"))
    api.reply(reasoning("c", "ENC-3"), text("done with it"))
    await session.send(result("c3", "r3"), result("c2", "r2"), user("two"))
    await session.send(user("three"))
    assert len(api.requests) == 4
    for shorter, longer in zip(api.requests, api.requests[1:], strict=False):
        assert longer.input[: len(shorter.input)] == shorter.input
        for key in ("tools", "model", "reasoning", "text", "prompt_cache_key"):
            assert longer.body[key] == shorter.body[key]
    assert _conversation(api.last) == [
        ("developer", "NOTE-1"),
        ("user", "one"),
        ("reasoning", "ENC-1"),
        ("assistant", "t"),
        ("call", "c1"),
        ("result", "c1=r1"),
        ("developer", "NOTE-2"),
        ("reasoning", "ENC-2"),
        ("call", "c2"),
        ("call", "c3"),
        ("result", "c2=r2"),
        ("result", "c3=r3"),
        ("user", "two"),
        ("reasoning", "ENC-3"),
        ("assistant", "done with it"),
        ("user", "three"),
    ]
    # The arguments stay as the model wrote them.
    assert '{\\"command\\":  \\"\\\\u0061\\"}' in api.last.dump()


async def test_reopened_session_sends_the_same_conversation(
    api: ScriptedResponses, session: Session, tmp_path: Path
) -> None:
    api.reply(reasoning("a", "ENC-1"), text("t"), call("Bash", {"command": "é"}, "c1"))
    await session.send(notice("NOTE"), user("one"))
    api.reply(reasoning("b", "ENC-2"), text("two"))
    await session.send(result("c1", "r1"), user("more"))
    source, anchor = await session.upload(), session.anchor
    await session.send(user("three"))
    live = api.last

    other = await _host(tmp_path / "other")
    try:
        session.host, session.epoch = other, 2
        session.anchor = anchor
        await session.send(user("three"), transcript=source)
    finally:
        await other.close()

    def without_ids(request: Request) -> list[dict[str, Any]]:
        # Codex names the prompt anew in every thread, and the last message is a new one.
        head, *middle, tail = request.input
        return [head | {"id": ""}, *middle, tail | {"id": ""}]

    assert without_ids(api.last) == without_ids(live)
    assert ("reasoning", "ENC-1") in _conversation(api.last)


async def test_parallel_calls_take_results_in_any_order(
    api: ScriptedResponses, session: Session
) -> None:
    api.reply(
        call("Read", {"p": "a"}, "c1"),
        call("Read", {"p": "b"}, "c2"),
        call("Bash", {"command": "x"}, "c3"),
        call("Bash", {"command": "y"}, "c4"),
    )
    answer = await session.send(user("work"))
    assert answer.done["finish_reason"] == "tool_calls"
    assert answer.calls == [
        ("c1", "Read", {"p": "a"}),
        ("c2", "Read", {"p": "b"}),
        ("c3", "Bash", {"command": "x"}),
        ("c4", "Bash", {"command": "y"}),
    ]
    assert answer.result is not None
    assert answer.result["open_tool_calls"] == ["c1", "c2", "c3", "c4"]
    process = _processes()
    # Nothing goes on while the calls are open.
    await asyncio.sleep(0.5)
    assert len(api.requests) == 1

    answer = await session.send(
        result("c4", "four"), result("c2", "two"), result("c3", "3", is_error=True), result("c1")
    )
    assert answer.text == "done"
    results = {value for role, value in _conversation(api.last) if role == "result"}
    assert results == {"c1=", "c2=two", "c3=3", "c4=four"}
    assert _processes() == process
    assert len(api.requests) == 2


async def test_notices_and_user_text_arrive_with_results(
    api: ScriptedResponses, session: Session
) -> None:
    api.reply(call("Bash", {}, "c1"))
    await session.send(user("start"))
    long = "L" * 1_500_000 + "LONG-END"
    await session.send(result("c1", "R" * 300_000), notice(long), user("USER-TEXT"))
    assert _conversation(api.last)[-3:] == [
        ("result", "c1=" + "R" * 300_000),
        ("developer", long),
        ("user", "USER-TEXT"),
    ]
    # Text that joins tool work must not start a turn of its own.
    await asyncio.sleep(0.5)
    assert len(api.requests) == 2


@pytest.mark.parametrize("with_transcript", [True, False])
async def test_killed_with_an_open_call_and_resumed_elsewhere(
    api: ScriptedResponses, session: Session, tmp_path: Path, with_transcript: bool
) -> None:
    await session.send(user("first"))
    api.reply(text("calling"), call("Bash", {"command": "x"}, "c1"))
    await session.send(user("work"))
    (process,) = _processes()
    process.send_signal(signal.SIGKILL)

    other = await _host(tmp_path / "other")
    try:
        session.host, session.epoch = other, 2
        delta = [result("c1", "RESULT"), notice("NOTICE"), user("USER-TEXT")]
        if with_transcript:
            answer = await session.send(*delta, transcript=await session.upload())
        else:
            session.anchor = None
            answer = await session.send(
                user("first"),
                assistant("ok"),
                user("work"),
                assistant("calling", ("c1", "Bash", {"command": "x"})),
                *delta,
            )
        assert answer.text == "done"
        assert _conversation(api.last) == [
            ("user", "first"),
            ("assistant", "ok"),
            ("user", "work"),
            ("assistant", "calling"),
            ("call", "c1"),
            ("result", "c1=RESULT"),
            ("developer", "NOTICE"),
            ("user", "USER-TEXT"),
        ]
    finally:
        await other.close()


async def test_idle_death_is_noticed(api: ScriptedResponses, session: Session) -> None:
    await session.send(user("first"))
    (process,) = _processes()
    process.kill()
    async with asyncio.timeout(10):
        while session.host.status()["codex_cli"]["live_sessions"]:
            await asyncio.sleep(0.05)


async def test_foreign_messages_reopen_the_session(
    api: ScriptedResponses, session: Session
) -> None:
    await session.send(user("first"))
    long_id = "call_" + "x" * 80
    answer = await session.send(
        user("elsewhere"),
        assistant("", ("call.1|x", "Bash", {}), (long_id, "Bash", {})),
        result(long_id, "two"),
        user("between"),
        result("call.1|x", "one"),
        assistant("FOREIGN"),
        user("back"),
    )
    assert answer.text == "ok"
    conversation = _conversation(api.last)
    # The API takes at most 64 characters.
    (short_id,) = [v for r, v in conversation if r == "call" and v != "call.1|x"]
    assert len(short_id) <= 64
    assert conversation == [
        ("user", "first"),
        ("assistant", "ok"),
        ("user", "elsewhere"),
        ("call", "call.1|x"),
        ("call", short_id),
        ("result", f"{short_id}=two"),
        ("result", "call.1|x=one"),
        ("user", "between"),
        ("assistant", "FOREIGN"),
        ("user", "back"),
    ]


async def test_changed_config_applies_to_the_same_conversation(
    api: ScriptedResponses, session: Session
) -> None:
    await session.send(user("first"))
    session.config = _config(api, system_prompt="You are changed.", tools=TOOLS[:1])
    await session.send(user("second"))
    assert _shown(api.last.input[0]["content"]) == f"You are changed.\n\n{HOST_NOTE}"
    assert _PROMPT not in json.dumps(api.last.body)
    assert [tool["name"] for tool in api.last.body["tools"]] == ["Bash"]
    assert _shown(api.last.input[1]["content"]) == "first"


async def test_fork_reports_its_own_complete_transcript(
    api: ScriptedResponses, session: Session
) -> None:
    api.reply(call("Bash", {}, "c1"))
    await session.send(user("shared"))
    source = await session.upload(fork=True)
    fork = _session(session.host, session.config, anchor=session.anchor)
    await fork.send(result("c1", "FORKED"), user("branch"), transcript=source)
    assert fork.native_session_id != session.native_session_id
    # The source still waits for its own result.
    await session.send(result("c1", "ORIGINAL"))
    assert "FORKED" not in api.last.dump()

    resumed = await fork.upload()
    await _close(fork)
    await fork.send(user("later"), transcript=resumed)
    assert _conversation(api.last) == [
        ("user", "shared"),
        ("call", "c1"),
        ("result", "c1=FORKED"),
        ("user", "branch"),
        ("assistant", "done"),
        ("user", "later"),
    ]


@pytest.mark.parametrize("open_call", [True, False])
async def test_full_context_is_compacted_with_the_controller_state(
    api: ScriptedResponses, session: Session, open_call: bool
) -> None:
    session.config = _config(api, context_window=200_000)
    blocks = [{"type": "text", "text": "fi"}, {"type": "text", "text": "rst"}]
    await session.send({"role": "user", "content": blocks})
    api.input_tokens = 181_000
    api.reply(call("Bash", {}, "c1") if open_call else text("big"))
    await session.send(user("work"))

    api.input_tokens = 1_500
    delta = [result("c1", "RESULT")] if open_call else []
    answer = await session.send(*delta, user("go on"), after_compaction=[notice("STATE")])
    assert answer.text == "ok"
    (event,) = answer.events("compaction")
    assert (event["trigger"], event["summary"]) == ("auto", api.summary)
    assert event["tokens_before"] > 180_000 > 10_000 > event["tokens_after"]
    assert answer.result is not None
    (extra,) = answer.events("usage")
    assert extra["usage"]["input_tokens"] == 1_500
    # One request for the summary, which knows the result, and one for the answer.
    assert len(api.requests) == 4
    assert ("RESULT" in api.requests[2].dump()) is open_call
    assert "STATE" not in api.requests[2].dump()
    first, work, summary, *rest = _conversation(api.last)
    assert (first, work) == (("user", "first"), ("user", "work"))
    assert summary[1].endswith(api.summary)
    assert rest == [("developer", "STATE"), ("user", "go on")]
    live = api.last

    source = await session.upload()
    await _close(session)
    await session.send(user("after"), transcript=source)
    assert api.last.input[1 : len(live.input)] == live.input[1:]
    assert _conversation(api.last)[-1] == ("user", "after")


async def test_large_input_is_compacted_before_it_is_sent(
    api: ScriptedResponses, session: Session
) -> None:
    session.config = _config(api, context_window=100_000)
    await session.send(user("first"))
    answer = await session.send(user("x" * 370_000))
    assert len(answer.events("compaction")) == 1
    assert "xxx" not in api.requests[1].dump()
    assert _conversation(api.last)[-1] == ("user", "x" * 370_000)


@pytest.mark.parametrize("open_call", [True, False])
async def test_compaction_of_codex_itself_is_replaced(
    api: ScriptedResponses, session: Session, open_call: bool
) -> None:
    """Cognis believes in a larger window than Codex, which then compacts first."""
    session.config = _config(api, context_window=2_000_000)
    api.input_tokens = 1_500_000
    api.reply(call("Bash", {}, "c1") if open_call else text("big"))
    await session.send(user("work"))
    api.input_tokens = 1_500
    delta = [result("c1", "RESULT")] if open_call else []
    answer = await session.send(
        *delta, notice("NOTICE"), user("go on"), after_compaction=[notice("STATE")]
    )
    assert [e["trigger"] for e in answer.events("compaction")] == ["auto"]
    assert answer.text == "ok"
    work, summary, *rest = _conversation(api.last)
    assert work == ("user", "work")
    assert summary[1].endswith(api.summary)
    assert rest == [("developer", "STATE"), ("developer", "NOTICE"), ("user", "go on")]
    # Codex may get its own request out before it is stopped; it is never answered twice.
    assert len(api.requests) in {3, 4}
    assert ("RESULT" in api.requests[-2].dump()) is open_call


async def test_context_that_stays_full_is_an_overflow(
    api: ScriptedResponses, session: Session
) -> None:
    session.config = _config(api, context_window=100_000)
    await session.send(user("first"))
    answer = await session.send(user("x" * 450_000))
    assert answer.error["category"] == "context_overflow"
    # Cognis need not ask Codex to compact again.
    assert answer.error["details"] == {"native_compaction_failed": True}
    summaries = [r for r in api.requests if "CHECKPOINT" in r.dump() and "xxx" not in r.dump()]
    assert len(summaries) == 1


async def test_overflow_after_a_compaction_is_not_compacted_again(
    api: ScriptedResponses, session: Session
) -> None:
    session.config = _config(api, context_window=200_000)
    await session.send(user("first"))
    api.input_tokens = 181_000
    await session.send(user("work"))
    api.input_tokens = 1_500
    api.fail(400, code="context_length_exceeded")
    answer = await session.send(user("go on"), after_compaction=[notice("STATE")])
    assert answer.error["category"] == "context_overflow"
    # Codex compacted in this exchange; Cognis need not ask it again.
    assert answer.error["details"] == {"native_compaction_failed": True}
    assert sum("CHECKPOINT" in request.dump() for request in api.requests) == 1


@pytest.mark.parametrize("live", [True, False])
@pytest.mark.parametrize("delta", [[], [user("PENDING-USER")]])
async def test_manual_compaction(
    api: ScriptedResponses, session: Session, live: bool, delta: list[dict[str, Any]]
) -> None:
    await session.send(user("first"))
    anchor, source = session.anchor, None
    if not live:
        source = await session.upload()
        await _close(session)
    answer = await session.send(
        *delta, compact=True, transcript=source, after_compaction=[notice("STATE")]
    )
    assert answer.text == api.summary
    assert [e["trigger"] for e in answer.events("compaction")] == ["manual"]
    # A compaction that took input has seen more than the old anchor.
    assert (session.anchor == anchor) == (not delta)
    assert len(api.requests) == 2
    assert api.last.body.get("tools", []) == []

    await session.send(user("second"))
    conversation = _conversation(api.last)
    assert conversation.count(("user", "PENDING-USER")) == len(delta)
    assert conversation[-2:] == [("developer", "STATE"), ("user", "second")]
    assert conversation[-3][1].endswith(api.summary)


async def test_compaction_with_a_pending_result(api: ScriptedResponses, session: Session) -> None:
    api.reply(call("Bash", {}, "c1"))
    await session.send(user("work"))
    answer = await session.send(result("c1", "PENDING-RESULT"), compact=True)
    assert answer.text == api.summary
    assert "PENDING-RESULT" in api.last.dump()
    assert len(api.requests) == 2


@pytest.mark.parametrize(
    ("status", "error", "category"),
    [
        (401, {}, "authentication"),
        (403, {}, "authentication"),
        (429, {}, "rate_limit"),
        (429, {"type": "insufficient_quota", "code": "insufficient_quota"}, "quota_exhausted"),
        (400, {"code": "context_length_exceeded"}, "context_overflow"),
        (400, {}, "invalid_request"),
        (500, {}, "provider_5xx"),
        (503, {}, "provider_5xx"),
    ],
)
async def test_provider_errors_send_one_request_and_close(
    api: ScriptedResponses, session: Session, status: int, error: dict[str, Any], category: str
) -> None:
    await session.send(user("first"))
    source = await session.upload()
    api.fail(status, times=3, **error)
    answer = await session.send(user("second"))
    assert answer.result is None
    assert answer.error["code"] == "harness_provider"
    assert answer.error["category"] == category
    assert len(api.requests) == 2
    assert _processes() == []
    api._queue.clear()
    await session.send(user("third"), transcript=source)
    assert _conversation(api.last) == [("user", "first"), ("assistant", "ok"), ("user", "third")]


async def test_credentials_in_a_provider_error_are_removed(
    api: ScriptedResponses, session: Session, caplog: pytest.LogCaptureFixture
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


async def test_failure_inside_the_stream(api: ScriptedResponses, session: Session) -> None:
    api.reply(
        text("half"),
        failed={
            "code": "rate_limit_exceeded",
            "message": "Rate limit reached. Please try again in 11.054s.",
        },
    )
    answer = await session.send(user("go"))
    assert answer.error["category"] == "rate_limit"
    assert answer.error["retry_after_seconds"] == pytest.approx(11.054)
    assert len(api.requests) == 1


async def test_rate_limit_tells_when_it_ends(api: ScriptedResponses, session: Session) -> None:
    api.fail(429, headers={"retry-after": "120"})
    answer = await session.send(user("hi"))
    assert answer.error["retry_after_seconds"] == pytest.approx(120, abs=30)


def _token(account: str, serial: int, expires_at: int = 4_102_444_800) -> str:
    """A synthetic ChatGPT access token."""

    def part(value: dict[str, Any]) -> str:
        return base64.urlsafe_b64encode(json.dumps(value).encode()).decode().rstrip("=")

    claims = {
        "https://api.openai.com/auth": {"chatgpt_account_id": account, "chatgpt_plan_type": "pro"},
        "exp": expires_at,
    }
    return f"{part({'alg': 'none'})}.{part(claims)}.{serial:06d}"


async def test_subscription_token_and_its_replacement(
    api: ScriptedResponses, session: Session, tmp_path: Path
) -> None:
    session.kind, session.fingerprint = "subscription_token", "account-1"
    session.api_key = _token("account-1", 1)
    api.reply(call("Bash", {}, "c1"))
    await session.send(user("one"))
    assert api.last.credential == "000001"
    assert api.last.headers["chatgpt-account-id"] == "account-1"
    (process,) = _processes()
    assert session.api_key not in json.dumps([process.environ(), process.cmdline()])
    assert not _files_with(tmp_path, session.api_key)

    # The token expired meanwhile. One request fails; Codex gets no other token itself.
    source = await session.upload()
    api.fail(401)
    answer = await session.send(result("c1", "R"))
    assert answer.error["category"] == "authentication"
    assert len(api.requests) == 2

    session.api_key = _token("account-1", 2)
    answer = await session.send(result("c1", "R"), transcript=source)
    assert answer.text == "done"
    assert api.last.credential == "000002"
    # A token that the controller refreshed in time replaces the process, too.
    session.api_key = _token("account-1", 3)
    await session.send(user("two"))
    assert api.last.credential == "000003"
    assert _conversation(api.last)[0] == ("user", "one")


async def test_thread_start_is_repeated_while_a_sign_in_is_applied(
    api: ScriptedResponses, session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    session.kind, session.api_key = "subscription_token", _token("account-1", 1)
    request, refused = CodexProcess.request, []

    async def refuse_once(process: CodexProcess, method: str, **params: Any) -> Any:
        if method == "thread/start" and not refused:
            refused.append(method)
            raise CodexRequestError(
                "Session policy changed during startup; retry starting the thread"
            )
        return await request(process, method, **params)

    monkeypatch.setattr(CodexProcess, "request", refuse_once)
    answer = await session.send(user("SAY hello"))
    assert (answer.text, len(refused), len(api.requests)) == ("hello", 1, 1)


async def test_subscription_limit_is_reported(api: ScriptedResponses, session: Session) -> None:
    session.kind, session.api_key = "subscription_token", _token("account-1", 1)
    resets_at = int(time.time()) + 3_600
    api.fail(
        429,
        headers={
            "x-codex-primary-used-percent": "100",
            "x-codex-primary-window-minutes": "300",
            "x-codex-primary-reset-at": str(resets_at),
            "x-codex-secondary-used-percent": "40",
            "x-codex-secondary-window-minutes": "10080",
            "x-codex-secondary-reset-at": str(resets_at + 90_000),
        },
        type="usage_limit_reached",
        resets_at=resets_at,
        plan_type="pro",
    )
    answer = await session.send(user("hi"))
    assert answer.error["category"] == "quota_exhausted"
    assert answer.error["retry_after_seconds"] == pytest.approx(3_600, abs=60)
    events = answer.events("rate_limit")[-2:]
    assert [(e["window"], e["status"], e["utilization"]) for e in events] == [
        ("five_hour", "rejected", 1.0),
        ("seven_day", "allowed", 0.4),
    ]
    assert events[0]["resets_at"] == resets_at
    assert len(api.requests) == 1


async def test_token_without_an_account_is_refused(
    api: ScriptedResponses, session: Session
) -> None:
    session.kind = "subscription_token"
    answer = await session.send(user("hi"))
    assert answer.error["category"] == "authentication"
    assert api.requests == []


SCHEMA = {
    "type": "object",
    "properties": {"title": {"type": "string", "maxLength": 80}},
    "required": ["title"],
    "additionalProperties": False,
}


async def test_output_schema(api: ScriptedResponses, session: Session) -> None:
    session.config = _config(api, output_schema=SCHEMA)
    api.reply(text('{"title": "x"}'))
    answer = await session.send(user("title"), ephemeral=True)
    assert answer.text == '{"title": "x"}'
    assert answer.events("transcript") == []
    sent = api.last.body["text"]["format"]
    assert (sent["type"], sent["schema"]) == ("json_schema", SCHEMA)
    assert _processes() == []


async def test_ephemeral_exchange_ends_with_open_calls(
    api: ScriptedResponses, session: Session
) -> None:
    """A /v1 client runs its tools itself and sends the whole history again."""
    api.reply(call("Bash", {}, "c1"))
    answer = await session.send(user("work"), ephemeral=True, anchor=None)
    assert answer.result is not None and answer.result["open_tool_calls"] == ["c1"]
    assert _processes() == []
    answer = await session.send(
        user("work"),
        assistant("", ("c1", "Bash", {})),
        result("c1", "R1"),
        ephemeral=True,
        anchor=None,
    )
    assert answer.text == "done"
    assert _conversation(api.last)[-1] == ("result", "c1=R1")
    assert len(api.requests) == 2


async def test_output_limit_is_not_available(api: ScriptedResponses, session: Session) -> None:
    """Codex has no setting for it, so the limit is ignored; the specification says so."""
    session.config = _config(api, max_output_tokens=777)
    answer = await session.send(user("hi"))
    assert answer.text == "ok"
    assert "max_output_tokens" not in api.last.body


@pytest.mark.parametrize(
    ("reason", "finish"), [("max_output_tokens", "length"), ("content_filter", "content_filter")]
)
async def test_incomplete_answers_are_handed_over_after_one_request(
    api: ScriptedResponses, session: Session, reason: str, finish: str
) -> None:
    api.reply(text("half"), incomplete=reason)
    answer = await session.send(user("go"))
    assert (answer.text, answer.done["finish_reason"]) == ("half", finish)
    await asyncio.sleep(0.3)
    assert len(api.requests) == 1
    source = await session.upload()
    await session.send(user("continue"), transcript=source)
    assert _conversation(api.last) == [("user", "go"), ("assistant", "half"), ("user", "continue")]


@pytest.mark.parametrize(
    ("name", "arguments"), [("Missing", '{"a": 1}'), ("Bash", '{"command": "x'), ("Bash", "")]
)
async def test_calls_codex_would_answer_itself_are_handed_over(
    api: ScriptedResponses, session: Session, name: str, arguments: str
) -> None:
    api.reply(call("Read", {}, "c0"), call(name, arguments, "c1"), text("after"))
    answer = await session.send(user("go"))
    streamed = [
        (part.get("id"), part["function"]["arguments"])
        for chunk in answer.chunks
        for part in chunk.get("tool_calls") or []
    ]
    assert streamed == [("c0", "{}"), ("c1", arguments)]
    assert answer.done["usage"]["prompt_tokens"] == 1000
    assert answer.result is not None and answer.result["open_tool_calls"] == ["c0", "c1"]
    source = await session.upload()
    await session.send(result("c0", "zero"), result("c1", "no such tool"), transcript=source)
    assert [part for part in _conversation(api.last) if part[0] == "result"] == [
        ("result", "c0=zero"),
        ("result", "c1=no such tool"),
    ]
    assert len(api.requests) == 2


async def test_answer_codex_would_continue_is_handed_over_alone(
    api: ScriptedResponses, session: Session
) -> None:
    api.reply(text("first answer"), end_turn=False)
    api.reply(text("second answer"))
    answer = await session.send(user("go"))
    assert (answer.text, answer.done["finish_reason"]) == ("first answer", "stop")
    assert _processes() == []
    source = await session.upload()
    await session.send(user("next"), transcript=source)
    assert _conversation(api.last) == [
        ("user", "go"),
        ("assistant", "first answer"),
        ("user", "next"),
    ]


@pytest.mark.parametrize("end", ["status", "stream", "incomplete", "death"])
async def test_failed_second_request_of_codex_does_not_change_the_answer(
    api: ScriptedResponses, session: Session, end: str
) -> None:
    api.reply(text("first answer"), end_turn=False)
    if end == "status":
        api.fail(500)
    elif end == "stream":
        api.reply(failed={"code": "rate_limit_exceeded", "message": "Rate limit reached"})
    elif end == "incomplete":
        api.reply(incomplete="max_output_tokens")
    else:
        api.reply(hold=asyncio.Event())
    task = asyncio.create_task(session.send(user("go")))
    if end == "death":
        async with asyncio.timeout(20):
            while len(api.requests) < 2:
                await asyncio.sleep(0.01)
        for process in _processes():
            process.kill()
    answer = await task
    assert (answer.text, answer.done["finish_reason"]) == ("first answer", "stop")
    assert answer.done["usage"]["prompt_tokens"] == 1000
    assert len(api.requests) == 2
    assert _processes() == []
    await session.send(user("next"), transcript=await session.upload())
    assert _conversation(api.last) == [
        ("user", "go"),
        ("assistant", "first answer"),
        ("user", "next"),
    ]


async def test_silent_request_of_codex_does_not_hold_up_the_answer(
    api: ScriptedResponses, session: Session
) -> None:
    api.reply(text("first answer"), end_turn=False)
    api.reply(hold=asyncio.Event())
    async with asyncio.timeout(20):
        answer = await session.send(user("go"))
    assert (answer.text, answer.done["finish_reason"]) == ("first answer", "stop")
    assert _processes() == []


async def test_finished_answer_is_not_replaced_by_a_compaction(
    api: ScriptedResponses, session: Session
) -> None:
    session.config = _config(api, context_window=2_000_000)
    api.input_tokens = 1_500_000
    api.reply(text("first answer"), end_turn=False)
    answer = await session.send(user("go"))
    assert answer.text == "first answer"
    assert answer.events("compaction") == []
    assert "first answer" in json.dumps(session.entries)


async def test_single_unknown_tool_ends_the_turn(api: ScriptedResponses, session: Session) -> None:
    api.reply(call("Missing", {}, "c1"))
    answer = await session.send(user("go"))
    assert answer.calls == [("c1", "Missing", {})]
    await asyncio.sleep(0.5)
    assert len(api.requests) == 1


async def test_interrupt_while_streaming(api: ScriptedResponses, session: Session) -> None:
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
    assert _conversation(api.last) == [("user", "first"), ("assistant", "ok"), ("user", "third")]


async def test_close_with_an_open_call(api: ScriptedResponses, session: Session) -> None:
    api.reply(call("Bash", {}, "c1"))
    await session.send(user("work"))
    source = await session.upload()
    await _close(session)
    assert _processes() == []
    # The interrupted call got no result; the user moved on.
    await session.send(user("something else"), transcript=source)
    *_, (kind, output), last = _conversation(api.last)
    assert kind == "result" and "interrupted" in output
    assert last == ("user", "something else")


async def test_idle_closing_keeps_an_open_call(api: ScriptedResponses, session: Session) -> None:
    # Shorter than the setting allows.
    await session.host.configure(session.host.config.model_copy(update={"idle_seconds": 0.1}))
    api.reply(call("Bash", {}, "c1"))
    await session.send(user("work"))
    async with asyncio.timeout(10):
        while _processes():
            await asyncio.sleep(0.05)
    source = await session.upload()
    answer = await session.send(result("c1", "LATE"), transcript=source)
    assert answer.text == "done"
    assert ("result", "c1=LATE") in _conversation(api.last)


async def test_two_credentials_side_by_side(api: ScriptedResponses, host: HarnessHost) -> None:
    first = _session(host, _config(api), api_key="synthetic-key-aaaaaa")
    second = _session(host, _config(api), api_key=_token("account-2", 2), kind="subscription_token")
    await asyncio.gather(first.send(user("ONE")), second.send(user("TWO")))
    seen = {
        request.credential: "ONE" if "ONE" in request.dump() else "TWO" for request in api.requests
    }
    assert seen == {"aaaaaa": "ONE", "000002": "TWO"}
    assert len(_processes()) == 2


def _files_with(directory: Path, value: str) -> list[Path]:
    return [
        path
        for path in directory.rglob("*")
        if path.is_file() and not path.is_symlink() and value.encode() in path.read_bytes()
    ]


async def test_environment_and_disk_do_not_leak(
    api: ScriptedResponses, session: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COGNIS_SYNTHETIC_SECRET", "must-not-leak")
    monkeypatch.setenv("OPENAI_API_KEY", "must-not-leak")
    api.reply(text("SPOKEN"), call("Bash", {}, "c1"))
    await session.send(user("hi"))
    (process,) = _processes()
    environment = process.environ()
    assert "must-not-leak" not in environment.values()
    assert session.api_key in environment.values()
    assert session.api_key not in " ".join(process.cmdline())
    assert not _files_with(tmp_path, session.api_key)


@pytest.mark.parametrize(
    ("kind", "key", "expected"),
    [
        ("api_key", "synthetic-key", set()),
        # Codex asks once per process how ChatGPT routes the account.
        ("subscription_token", _token("account-1", 1), {b"CONNECT chatgpt.com:443 HTTP/1.1"}),
    ],
)
async def test_connections_beside_the_model(
    api: ScriptedResponses,
    session: Session,
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    key: str,
    expected: set[bytes],
) -> None:
    """Every host but the endpoint is behind a proxy that records who wants to connect."""
    wanted: set[bytes] = set()

    async def record(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        wanted.add((await reader.readline()).strip())
        writer.close()

    async with await asyncio.start_server(record, "127.0.0.1", 0) as proxy:
        for name in ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy"):
            monkeypatch.setenv(name, f"http://127.0.0.1:{proxy.sockets[0].getsockname()[1]}")
        session.kind, session.api_key = kind, key
        api.reply(call("Bash", {}, "c1"))
        await session.send(user("hi"))
        await asyncio.sleep(2)
        await session.send(result("c1", "r"))
    assert wanted == expected


async def test_images_reach_the_model(api: ScriptedResponses, session: Session) -> None:
    image = {"type": "image", "media_type": "image/png", "data_base64": _PNG}
    api.reply(call("Read", {}, "c1"))
    await session.send({"role": "user", "content": [{"type": "text", "text": "look"}, image]})
    await session.send(result("c1", **image))
    url = f"data:image/png;base64,{_PNG}"
    *_, message, _, output = api.last.input
    assert message["content"][1]["image_url"] == url
    assert [(part["type"], part["image_url"]) for part in output["output"]] == [
        ("input_image", url)
    ]


async def test_tool_schemas_lose_nothing(api: ScriptedResponses, session: Session) -> None:
    small = {
        "type": "object",
        "title": "Small",
        "properties": {
            "limit": {
                "type": "integer",
                "description": "How many.",
                "minimum": 1,
                "maximum": 50,
                "default": 20,
            },
            "mode": {"type": "string", "enum": ["a", "b"]},
            "when": {"anyOf": [{"type": "string", "format": "date"}, {"type": "null"}]},
        },
        "required": ["mode"],
        "additionalProperties": False,
    }
    large = {
        "type": "object",
        "properties": {
            f"p{n}": {"type": "object", "description": "d" * 60, "properties": {"a": small}}
            for n in range(20)
        },
    }
    session.config = _config(
        api,
        tools=[
            HarnessTool(name="small-tool_1", description="Small.", input_schema=small),
            HarnessTool(name="large", description="Large.", input_schema=large),
        ],
    )
    await session.send(user("hi"))
    first, second = api.last.body["tools"]
    assert (first["name"], first["description"]) == ("small-tool_1", "Small.")
    parameters = first["parameters"]
    limit = parameters["properties"].pop("limit")
    assert limit == {
        "type": "integer",
        "description": 'How many.\nJSON schema: {"minimum":1,"maximum":50,"default":20}',
    }
    assert parameters == {
        "type": "object",
        "properties": {
            "mode": {"type": "string", "enum": ["a", "b"]},
            "when": {
                "anyOf": [
                    {"type": "string", "description": 'JSON schema: {"format":"date"}'},
                    {"type": "null"},
                ]
            },
        },
        "required": ["mode"],
        "additionalProperties": False,
    }
    introduction, _, schema = second["description"].rpartition("\n")
    assert introduction.startswith("Large.")
    assert json.loads(schema) == large


async def test_reserved_tool_name_is_a_request_error(
    api: ScriptedResponses, session: Session
) -> None:
    session.config = _config(api, tools=[HarnessTool(name="mcp__a__b", input_schema={})])
    answer = await session.send(user("hi"))
    assert answer.error["category"] == "invalid_request"
    assert "mcp__a__b" in answer.error["message"]
    assert api.requests == []


async def test_slash_commands_and_mentions_are_plain_text(
    api: ScriptedResponses, session: Session
) -> None:
    for prompt in ("/compact", "@/etc/hostname", "!ls", "$skill"):
        await session.send(user(prompt))
        assert _conversation(api.last)[-1] == ("user", prompt)


@pytest.mark.parametrize("streaming", [False, True])
async def test_no_orphan_after_the_executor_is_killed(
    api: ScriptedResponses, tmp_path: Path, streaming: bool
) -> None:
    if streaming:
        api.reply(text("partial answer"), hold=asyncio.Event())
    else:
        api.reply(call("Bash", {}, "c1"))
    executor = await asyncio.create_subprocess_exec(
        sys.executable,
        "-c",
        "import asyncio, sys\n"
        "from pathlib import Path\n"
        "from tests.unit import test_harness_codex as t\n"
        "class Api: url = sys.argv[1]\n"
        "async def main():\n"
        "    host = await t._host(Path(sys.argv[2]))\n"
        "    session = t._session(host, t._config(Api))\n"
        "    async for chunk in host.stream_complete(session.request(t.user('go'))):\n"
        "        if chunk.get('content') or chunk.get('done'): print('ready', flush=True)\n"
        "    await asyncio.sleep(60)\n"
        "asyncio.run(main())\n",
        api.url,
        str(tmp_path),
        stdout=asyncio.subprocess.PIPE,
        env={**os.environ, "COGNIS_TEST_CODEX_PATH": str(_ROOT)},
    )
    assert executor.stdout is not None
    assert await asyncio.wait_for(executor.stdout.readline(), 30) == b"ready\n"
    (process,) = _processes(executor.pid)
    executor.kill()
    await executor.wait()
    async with asyncio.timeout(5):
        while process.is_running() and process.status() != psutil.STATUS_ZOMBIE:
            await asyncio.sleep(0.05)
