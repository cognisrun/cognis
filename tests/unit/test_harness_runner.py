"""Harness sessions behind the executor's controller connection, with the fake adapter."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest

from cognis.executor import runner as runner_module
from cognis.executor.runner import ExecutorConfig, ExecutorRunner
from cognis.providers.llm.harness_contracts import HarnessConfig, HarnessTranscriptEvent
from cognis.tools.executor.shell import SHELL_MANAGER_KEY, cleanup_shell_manager
from tests.support.harness import Session, transcript_part, user
from tests.unit.test_harness_host import FakeAdapter


class Controller:
    """The controller's end of the WebSocket."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self._incoming: asyncio.Queue[str | None] = asyncio.Queue()
        self._changed = asyncio.Event()

    async def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))
        self._changed.set()

    def __aiter__(self) -> Controller:
        return self

    async def __anext__(self) -> str:
        message = await self._incoming.get()
        if message is None:
            raise StopAsyncIteration
        return message

    def notify(self, method: str, params: dict[str, Any], msg_id: str | None = None) -> None:
        self._incoming.put_nowait(
            json.dumps({"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params})
        )

    def disconnect(self) -> None:
        self._incoming.put_nowait(None)

    async def wait_for(self, match: Callable[[dict[str, Any]], bool]) -> dict[str, Any]:
        # The first configure imports the inference stack.
        async with asyncio.timeout(60):
            while True:
                for message in self.sent:
                    if match(message):
                        return message
                self._changed.clear()
                await self._changed.wait()

    async def call(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        msg_id = f"rpc-{len(self.sent)}-{method}"
        self.notify(method, params, msg_id)
        return await self.wait_for(lambda m: m.get("id") == msg_id)

    def complete(self, request_id: str, session: Session, *delta: dict[str, Any]) -> None:
        request = session.request(*delta)
        self.notify(
            "llm.complete",
            {
                "request_id": request_id,
                "model": "m",
                "messages": [],
                "backend": "harness",
                "request_kwargs": json.loads(json.dumps(request.request_kwargs)),
            },
            f"start-{request_id}",
        )

    async def done(self, request_id: str) -> dict[str, Any]:
        message = await self.wait_for(
            lambda m: m.get("method") == "llm.done" and m["params"]["request_id"] == request_id
        )
        params: dict[str, Any] = message["params"]
        return params


class Env:
    def __init__(self, adapter: FakeAdapter, installed: Path) -> None:
        self.adapter = adapter
        self.controller = Controller()
        self.runner = ExecutorRunner(ExecutorConfig(executor_id="remote", controller_token="t"))
        self._settings = {"claude_code_path": str(installed)}

    async def configure(self, **params: Any) -> dict[str, Any]:
        config = {"harness_runtime": self._settings, **params.pop("config", {})}
        return await self.controller.call("executor.configure", {"config": config, **params})

    def session(self) -> Session:
        assert self.runner._harness_host is not None
        return Session(self.runner._harness_host, HarnessConfig(model="m", system_prompt="p"))

    async def busy(self) -> str:
        """Start an exchange that never finishes by itself."""
        started = asyncio.Event()

        async def forever() -> None:
            started.set()
            await asyncio.Event().wait()

        self.adapter.answer = forever
        self.controller.complete("busy", self.session(), user("a"))
        await asyncio.wait_for(started.wait(), 5)
        return "busy"


@pytest.fixture
async def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[Env]:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    adapter = FakeAdapter()
    monkeypatch.setattr("cognis.executor.harness.claude.ClaudeAdapter", lambda: adapter)
    monkeypatch.setattr(runner_module, "_HARNESS_STATUS_DELAY", 0.01)
    installed = tmp_path / "installed"
    (installed / "fake").mkdir(parents=True)
    (installed / "fake/run").touch(mode=0o755)
    (installed / "fake/_cli_version.py").write_text('__cli_version__ = "2.4.0"\n')
    env = Env(adapter, installed)
    loop = asyncio.create_task(env.runner._run_connection_loops(env.controller))
    yield env
    env.controller.disconnect()
    await asyncio.wait({loop}, timeout=10)
    if env.runner._harness_host is not None:
        await env.runner._harness_host.close()
    assert adapter.running == set()


async def test_configure_reports_the_installation(env: Env) -> None:
    answer = (await env.configure())["result"]
    status = answer["runtime_metadata"]["harness_runtimes"]["claude_code"]
    assert (status["state"], status["version"], status["live_sessions"]) == ("ready", "2.4.0", 0)
    assert env.runner._capability_report is not None
    ready = env.runner._build_ready_params(None, env.runner._capability_report)
    assert ready["harness_protocol"] == "harness-v1"
    assert ready["harness_without_local_inference"] is True
    assert ready["harness_prompt_cache_ttl"] is True
    assert ready["harness_runtimes"]["claude_code"]["state"] == "ready"
    prepared = await env.controller.call("harness.prepare", {"harness": "claude_code"})
    assert prepared["result"] == status


async def test_local_inference_off_serves_a_harness_but_no_local_model(env: Env) -> None:
    answer = (await env.configure(config={"local_inference_enabled": False}))["result"]
    assert answer["capabilities"]["local_inference"] is False
    prepared = await env.controller.call("harness.prepare", {"harness": "claude_code"})
    assert prepared["result"]["state"] == "ready"
    env.controller.complete("r1", env.session(), user("a"))
    assert (await env.controller.done("r1"))["error"] is None

    local = {"request_id": "r2", "model": "m", "messages": []}
    # Neither a local model nor speech, which is handled before the backend is looked at.
    for params in (local, {**local, "backend": "harness", "speech_operation": "transcribe"}):
        refused = await env.controller.call("llm.complete", params)
        assert refused["error"]["message"] == "Local inference is disabled on this executor"


async def test_exchange_passes_harness_events_and_the_result(env: Env) -> None:
    await env.configure()
    env.controller.complete("r1", env.session(), user("a"))
    done = await env.controller.done("r1")
    assert done["backend_metadata"]["harness"]["native_version"] == "2.4.0"
    chunks = [m["params"] for m in env.controller.sent if m.get("method") == "llm.chunk"]
    assert [c["harness_event"]["entries"] for c in chunks if "harness_event" in c] == [[{"n": 1}]]


@pytest.mark.parametrize(
    "tools",
    [
        {"enabled_tools": ["bash"]},
        {"enabled_tool_groups": ["filesystem"]},
        {
            "skill_manifests": [
                {"skill_id": "s", "tools": [{"name": "t", "recipe": {"entry": "true"}}]}
            ]
        },
        # A server that does not start is configured all the same.
        {
            "mcp_servers": [
                {"server_id": "s", "name": "s", "transport": "stdio", "command": "/nonexistent"}
            ]
        },
    ],
)
async def test_agent_tools_keep_and_serve_harness_sessions(env: Env, tools: dict[str, Any]) -> None:
    await env.configure()
    env.controller.complete("r1", env.session(), user("a"))
    await env.controller.done("r1")
    assert "result" in await env.configure(**tools)
    assert len(env.adapter.running) == 1
    env.controller.complete("r2", env.session(), user("a"))
    assert (await env.controller.done("r2"))["error"] is None


async def test_replaced_mcp_server_keeps_harness_sessions(env: Env) -> None:
    await env.configure()
    env.controller.complete("r1", env.session(), user("a"))
    await env.controller.done("r1")
    server = {"server_id": "s", "name": "s", "transport": "stdio", "command": "/nonexistent"}
    answer = await env.controller.call(
        "executor.mcp.replace_server",
        {
            "server_id": "s",
            "server": server,
            "credential_revision": {},
            "config_version": env.runner._config_version,
        },
    )
    assert answer["result"]["state"] == "failed"
    assert len(env.adapter.running) == 1
    env.controller.complete("r2", env.session(), user("a"))
    assert (await env.controller.done("r2"))["error"] is None


async def test_reconfiguration_keeps_the_owner_of_background_commands(env: Env) -> None:
    await env.configure(enabled_tools=["bash"])
    manager = env.runner._runtime_metadata[SHELL_MANAGER_KEY]
    await env.configure()
    # A call that began before the reconfiguration hands its process over afterwards.
    process = await asyncio.create_subprocess_exec("sleep", "60", start_new_session=True)
    await manager.start(
        shell_id="s1", command="sleep 60", description=None, cwd="/", process=process
    )
    await cleanup_shell_manager(env.runner._runtime_metadata)
    assert process.returncode is not None


async def test_invalid_setting_keeps_the_previous_one(env: Env) -> None:
    await env.configure()
    answer = await env.configure(
        config={"harness_runtime": {"max_sessions": 0}}, enabled_tools=["bash"]
    )
    assert "error" in answer
    env.controller.complete("r1", env.session(), user("a"))
    assert (await env.controller.done("r1"))["error"] is None


async def test_cancel_is_acknowledged_after_the_session_ended(env: Env) -> None:
    await env.configure()
    request_id = await env.busy()
    answer = await env.controller.call("llm.cancel", {"request_id": request_id})
    assert answer["result"]["cancelled"] is True
    assert env.adapter.running == set()
    assert env.adapter.sessions[0].interrupted


async def test_lost_connection_ends_a_running_exchange(env: Env) -> None:
    await env.configure()
    await env.busy()
    env.controller.disconnect()
    async with asyncio.timeout(5):
        while env.adapter.running:
            await asyncio.sleep(0.01)


async def test_transcript_upload_and_close(env: Env) -> None:
    await env.configure()
    controller = env.controller
    # Sent without waiting for each answer; the order of the connection counts.
    lines = [b'{"n": 1}\n', b'{"n": 2}\n', b'{"n": 3}\n']
    for index, data in enumerate(lines):
        controller.notify(
            "harness.transcript_part",
            transcript_part("t1", index, data, last=index == 2),
            f"part-{index}",
        )
    assert (await controller.wait_for(lambda m: m.get("id") == "part-2"))["result"] == {
        "received": 3
    }
    session = env.session()
    session.anchor = "stored"
    request = session.request(
        user("a"),
        transcript={"transfer_id": "t1", "native_session_id": "n", "native_version": "2.4.0"},
    )
    controller.notify(
        "llm.complete",
        {
            "request_id": "r1",
            "model": "m",
            "messages": [],
            "backend": "harness",
            "request_kwargs": request.request_kwargs,
        },
        "start",
    )
    assert (await controller.done("r1"))["error"] is None
    transcript = env.adapter.sessions[0].spec.transcript[None].read_bytes()
    assert transcript.startswith(b"".join(lines))

    close = {"harness_session_id": session.session_id, "epoch": 2}
    assert (await controller.call("harness.close", close))["result"] == {"closed": True}
    stale = await controller.call("harness.close", {**close, "epoch": 1})
    assert stale["error"]["data"] == {"code": "harness_stale_epoch"}
    invalid = await controller.call(
        "harness.transcript_part", {"transfer_id": "t2", "data_base64": "c2VjcmV0"}
    )
    assert "c2VjcmV0" not in json.dumps(invalid)


async def test_status_changes_are_reported_promptly(env: Env) -> None:
    await env.configure()
    env.controller.complete("r1", env.session(), user("a"))
    # Long before the next regular heartbeat.
    async with asyncio.timeout(5):
        await env.controller.wait_for(
            lambda m: (
                m.get("method") == "executor.heartbeat"
                and "harness_runtimes" in m["params"]
                and m["params"]["harness_runtimes"]["claude_code"]["live_sessions"] == 1
            )
        )


async def test_long_transcripts_are_sent_in_several_events(env: Env) -> None:
    await env.configure()
    entries = [{"n": n, "text": "x" * 1_500_000} for n in range(6)]
    env.adapter.exchange_entries = entries
    session = env.session()
    env.controller.complete("r1", session, user("a"))
    await env.controller.done("r1")
    events = [
        HarnessTranscriptEvent.model_validate(m["params"]["harness_event"])
        for m in env.controller.sent
        if m.get("method") == "llm.chunk" and "harness_event" in m["params"]
    ]
    assert len(events) > 1
    assert max(len(event.model_dump_json()) for event in events) < 5_000_000
    assert [e for event in events for e in event.entries] == [*entries, {"n": 1}]
