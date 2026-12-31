"""Credential values resolved for a tool call never come back in that call's output."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import os
import signal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from cognis.core.tool_router import ToolRouter
from cognis.executor.runner import ExecutorRunner
from cognis.executor.tool_definitions_runtime import BASH_OUTPUT_TOOL, BASH_TOOL
from cognis.models.agent import AgentDefinition, AgentPermissions
from cognis.models.credential import CredentialRecord
from cognis.models.session import SessionModel
from cognis.models.tool import (
    ExecutorCapabilities,
    ExecutorConfig,
    ExecutorHandle,
    Permission,
    ToolCall,
    ToolDefinition,
    ToolResult,
    ToolSource,
)
from cognis.providers.executor.websocket import WebSocketExecutorConnection
from cognis.tool_result_masking import (
    AMBIGUOUS_JSON_WITHHELD,
    MASKED_AT_SOURCE_KEY,
    SECRET_VALUES_KEY,
    ResolvedSecrets,
    mask_tool_result,
    sensitive_value_strings,
)
from cognis.tools.executor import shell as shell_module
from cognis.tools.executor.shell import (
    handle_bash,
    handle_bash_kill,
    handle_bash_output,
    set_background_shell_completion_callback,
)
from cognis.tools.registry import (
    RegisteredTool,
    ToolBackgroundControl,
    ToolBackgroundRequestOutcome,
    ToolExecutionContext,
    ToolRegistry,
)

from .test_executor_runner import DummyWebSocket, _contract_metadata

SECRET = "tkn-Zq81xWvY-synthetic"
PLACEHOLDER = "[REDACTED:secret]"
PAYLOAD = {"username": "alice@example.com", "password": "pw-Hk29LmQr-synthetic", "pin": "42"}


class _Credentials:
    def __init__(self, values: dict[str, Any]) -> None:
        self.values = values

    async def get_credential(self, credential_id: str, user_email: str) -> CredentialRecord:
        return CredentialRecord(
            credential_id=credential_id, user_email=user_email, kind="token", label="Service"
        )

    async def site_bindings(self, record: CredentialRecord) -> list[dict[str, str]]:
        del record
        return []

    async def resolve_ref(self, ref: str, *, agent: AgentDefinition, user_email: str) -> object:
        del agent, user_email
        return SimpleNamespace(
            value=self.values[ref], version=1, instance_id=None, linked_websites=()
        )


class _Guardrails:
    async def evaluate(self, **kwargs: Any) -> object:
        del kwargs
        return SimpleNamespace(
            decision="approve",
            reasoning=None,
            risk=None,
            path=None,
            latency_ms=0,
            call_id="eval-1",
        )


class _ShellExecutor:
    """Runs the real executor shell tools with the call's runtime metadata."""

    executor_id = "exec-a"
    executor_type = "local"

    def __init__(self, *, workdir: Path, legacy: bool = False) -> None:
        self.workdir = workdir
        # An older executor does not know ``secret_values``: it ignores them and
        # does not advertise the masking capability.
        self.legacy = legacy
        self.capabilities = ExecutorCapabilities(credential_masking=not legacy)
        self.shared: dict[str, Any] = {}
        self.calls: list[ToolCall] = []

    async def tool_execute(
        self,
        tool_call: ToolCall,
        timeout_seconds: int | None = None,
        output_chunk_callback: Any | None = None,
    ) -> ToolResult:
        del timeout_seconds
        self.calls.append(tool_call)
        metadata = dict(tool_call.runtime_metadata)
        if self.legacy:
            metadata.pop(SECRET_VALUES_KEY, None)
        context = ToolExecutionContext(
            executor_handle=ExecutorHandle(executor_id=self.executor_id, executor_type="local"),
            runtime_metadata=metadata,
            shared_runtime_metadata=self.shared,
            output_chunk_callback=output_chunk_callback,
        )
        arguments = {"workdir": str(self.workdir), **tool_call.arguments}
        handler = handle_bash if tool_call.name == "bash" else handle_bash_output
        return await handler(arguments, context)

    async def cancel_call(self, call_id: str) -> None:
        del call_id


class _ScriptedExecutor:
    """Returns a prepared result after streaming prepared chunks."""

    executor_id = "exec-b"
    executor_type = "local"

    def __init__(
        self, result: ToolResult, chunks: list[str] | None = None, *, masking: bool = True
    ) -> None:
        self.result = result
        self.chunks = chunks or []
        self.capabilities = ExecutorCapabilities(credential_masking=masking)
        self.calls: list[ToolCall] = []

    async def tool_execute(
        self,
        tool_call: ToolCall,
        timeout_seconds: int | None = None,
        output_chunk_callback: Any | None = None,
    ) -> ToolResult:
        del timeout_seconds
        self.calls.append(tool_call)
        for chunk in self.chunks:
            if output_chunk_callback is not None:
                await output_chunk_callback(chunk, "stdout")
        return self.result

    async def cancel_call(self, call_id: str) -> None:
        del call_id


def _agent() -> AgentDefinition:
    return AgentDefinition(
        agent_id="agent-a",
        owner_email="user@example.com",
        name="Agent A",
        tools={},
        permissions=AgentPermissions(
            tool_permissions={"*": Permission.ALLOW}, allowed_credentials=["svc"]
        ),
    )


def _session() -> SessionModel:
    return SessionModel(
        session_id="session-a",
        conversation_id="conv-a",
        user_email="user@example.com",
        agent_id="agent-a",
    )


def _router(values: dict[str, Any]) -> ToolRouter:
    return ToolRouter(
        guardrails=_Guardrails(),
        non_bypassable_patterns=[],
        credentials_provider=_Credentials(values),
    )


def _registry(*extra: ToolDefinition) -> ToolRegistry:
    registry = ToolRegistry()
    for definition in (BASH_TOOL, BASH_OUTPUT_TOOL, *extra):
        registry.register(RegisteredTool(definition=definition))
    return registry


def _bash(call_id: str, command: str, **arguments: Any) -> ToolCall:
    return ToolCall(
        call_id=call_id,
        name="bash",
        arguments={"command": command, "env": {"TOKEN": "$credential:svc.token"}, **arguments},
    )


async def _run(
    router: ToolRouter, call: ToolCall, executor: Any, registry: ToolRegistry, **kwargs: Any
) -> ToolResult:
    return await router.execute(call, _session(), _agent(), registry, executor, **kwargs)


class _FakeSocket:
    """Controller-side view of an executor's WebSocket."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.received: asyncio.Queue[Any] = asyncio.Queue()

    async def send_json(self, data: dict[str, Any]) -> None:
        self.sent.append(data)

    async def receive_json(self) -> dict[str, Any]:
        value = await self.received.get()
        if isinstance(value, BaseException):
            raise value
        return value

    async def close(self, code: int = 1000, reason: str | None = None) -> None:
        del code, reason


def _encoded() -> str:
    return base64.b64encode(SECRET.encode()).decode()


@pytest.mark.asyncio
async def test_bash_env_credential_echo_is_masked_with_its_base64_form(tmp_path: Path) -> None:
    router = _router({"$credential:svc.token": SECRET})
    executor = _ShellExecutor(workdir=tmp_path)

    result = await _run(
        router,
        _bash("c1", "echo plain=$TOKEN; printf %s $TOKEN | base64"),
        executor,
        _registry(),
    )

    assert SECRET not in result.output
    assert _encoded() not in result.output
    assert f"plain={PLACEHOLDER}" in result.output
    assert SECRET not in (result.metadata or {}).get("_raw_output", "")


@pytest.mark.asyncio
async def test_older_executor_final_result_is_still_masked_by_the_controller(
    tmp_path: Path,
) -> None:
    router = _router({"$credential:svc.token": SECRET})
    executor = _ShellExecutor(workdir=tmp_path, legacy=True)

    result = await _run(router, _bash("c2", "echo $TOKEN"), executor, _registry())

    assert SECRET not in result.output
    assert PLACEHOLDER in result.output


@pytest.mark.asyncio
async def test_value_ref_result_and_metadata_are_masked_but_status_is_kept() -> None:
    fill = ToolDefinition(
        name="browser_fill",
        description="fill",
        parameters={"type": "object", "properties": {}},
        source=ToolSource(type="local_mcp", server_name="browser", raw_tool_name="fill"),
    )
    router = _router({"$credential:svc.password": "completed"})
    executor = _ScriptedExecutor(
        ToolResult(
            output="filled completed",
            metadata={
                "status": "completed",
                "echo": ["x completed y"],
                "completed field": 1,
                "pid": 7,
            },
        )
    )

    result = await _run(
        router,
        ToolCall(
            call_id="c3",
            name="browser_fill",
            arguments={"selector": "#p", "value_ref": "$credential:svc.password"},
        ),
        executor,
        _registry(fill),
    )

    assert executor.calls[0].arguments["value"] == "completed"
    assert f"filled {PLACEHOLDER}" in result.output
    assert result.metadata is not None
    assert result.metadata["echo"] == [f"x {PLACEHOLDER} y"]
    # A dynamic key is content too.
    assert f"{PLACEHOLDER} field" in result.metadata
    # A secret equal to a protocol value must not rewrite the protocol field.
    assert result.metadata["status"] == "completed"
    assert result.metadata["pid"] == 7


@pytest.mark.asyncio
async def test_structured_credential_masks_its_string_form_and_long_leaves(
    tmp_path: Path,
) -> None:
    router = _router({"$credential:svc.token": PAYLOAD})
    executor = _ShellExecutor(workdir=tmp_path)

    result = await _run(
        router,
        _bash("c4", 'echo "$TOKEN"; echo "leaf=' + PAYLOAD["password"] + '"'),
        executor,
        _registry(),
    )

    assert str(PAYLOAD) not in result.output
    assert PAYLOAD["password"] not in result.output
    assert PAYLOAD["username"] not in result.output


def test_structure_masking_set_skips_short_leaves_and_short_values() -> None:
    strings = sensitive_value_strings(PAYLOAD)

    assert str(PAYLOAD) in strings
    assert json.dumps(PAYLOAD) in strings
    assert PAYLOAD["password"] in strings
    assert "42" not in strings
    assert sensitive_value_strings(SECRET) == {SECRET}
    assert sensitive_value_strings("abc") == set()


def test_json_output_stays_valid_json_and_short_secrets_are_not_masked() -> None:
    document = json.dumps({"id": 1, "token": SECRET, "items": [1, 2], SECRET: "key"})

    masked = mask_tool_result(ToolResult(output=document), [SECRET, "1"])

    parsed = json.loads(masked.output)
    assert parsed == {"id": 1, "token": PLACEHOLDER, "items": [1, 2], PLACEHOLDER: "key"}


@pytest.mark.asyncio
async def test_capable_executor_streams_only_masked_chunks_split_anywhere(
    tmp_path: Path,
) -> None:
    router = _router({"$credential:svc.token": SECRET})
    executor = _ShellExecutor(workdir=tmp_path)
    released: list[str] = []

    async def sink(delta: str, stream: str | None) -> None:
        del stream
        released.append(delta)

    cut = len(SECRET) // 2
    command = (
        f"printf 'a=%s' '{SECRET[:cut]}'; sleep 0.3; printf '%s b' '{SECRET[cut:]}'; "
        "echo; echo $TOKEN"
    )
    result = await _run(
        router, _bash("c5", command), executor, _registry(), output_chunk_callback=sink
    )

    streamed = "".join(released)
    assert SECRET[:6] not in streamed
    assert PLACEHOLDER in streamed
    assert SECRET not in result.output


@pytest.mark.asyncio
async def test_executor_progress_frames_never_carry_a_secret_fragment() -> None:
    runner = ExecutorRunner(ExecutorConfig(executor_id="remote", controller_token="t"))
    ws = DummyWebSocket()
    await runner._handle_configure(ws, "cfg", {"enabled_tools": ["bash"], "config": {}})
    ws.sent.clear()
    cut = len(SECRET) // 2

    await runner._handle_tool_execute(
        ws,
        "call-1",
        {
            "call_id": "call-1",
            "tool_name": "bash",
            "arguments": {
                "command": (
                    f"printf 'a=%s' '{SECRET[:cut]}'; sleep 0.3; printf '%s b' '{SECRET[cut:]}'"
                )
            },
            "runtime_metadata": {
                **_contract_metadata(runner, "bash"),
                SECRET_VALUES_KEY: [SECRET],
            },
        },
    )

    progress = [
        frame["params"]["delta"] for frame in ws.sent if frame.get("method") == "tool.progress"
    ]
    final = ws.sent[-1]["result"]
    assert progress
    assert SECRET[:6] not in "".join(progress)
    assert f"a={PLACEHOLDER} b" in "".join(progress)
    assert SECRET[:6] not in json.dumps(final)
    assert final[MASKED_AT_SOURCE_KEY] is True


async def _drive_tool_execute(
    conn: WebSocketExecutorConnection, socket: _FakeSocket, call: ToolCall, sink: Any
) -> tuple[ToolResult, ToolBackgroundRequestOutcome | None]:
    task = asyncio.create_task(conn.tool_execute(call, 5, sink))
    async with asyncio.timeout(5):
        while not any(frame.get("method") == "tool.execute" for frame in socket.sent):
            await asyncio.sleep(0.01)
    request_id = next(f["id"] for f in socket.sent if f.get("method") == "tool.execute")
    physical = call.executor_call_id
    for delta in (SECRET[:5], SECRET[5:] + " tail"):
        socket.received.put_nowait(
            {
                "jsonrpc": "2.0",
                "method": "tool.progress",
                "params": {"call_id": physical, "delta": delta, "stream": "stdout"},
            }
        )
    await asyncio.sleep(0.1)
    background = await conn.request_background(physical)
    socket.received.put_nowait(
        {
            "jsonrpc": "2.0",
            "id": request_id,
            "result": {"call_id": physical, "output": "done", "is_error": False},
        }
    )
    return await task, background


@pytest.mark.asyncio
async def test_websocket_without_masking_capability_forwards_no_progress_and_no_background() -> (
    None
):
    socket = _FakeSocket()
    conn = WebSocketExecutorConnection(socket, "exec-legacy", ExecutorCapabilities())
    conn.start_receiver()
    forwarded: list[str] = []

    async def sink(delta: str, stream: str | None) -> None:
        del stream
        forwarded.append(delta)

    call = ToolCall(
        call_id="c-ws",
        name="bash",
        arguments={},
        runtime_metadata={SECRET_VALUES_KEY: [SECRET]},
    )
    result, background = await _drive_tool_execute(conn, socket, call, sink)

    assert result.output == "done"
    assert forwarded == []
    assert background is ToolBackgroundRequestOutcome.NOT_BACKGROUNDABLE
    assert not any(frame.get("method") == "tool.background" for frame in socket.sent)


@pytest.mark.asyncio
async def test_websocket_with_masking_capability_forwards_progress() -> None:
    socket = _FakeSocket()
    conn = WebSocketExecutorConnection(
        socket, "exec-new", ExecutorCapabilities(credential_masking=True)
    )
    conn.start_receiver()
    forwarded: list[str] = []

    async def sink(delta: str, stream: str | None) -> None:
        del stream
        forwarded.append(delta)

    call = ToolCall(
        call_id="c-ws2",
        name="bash",
        arguments={},
        runtime_metadata={SECRET_VALUES_KEY: [SECRET]},
    )
    task = asyncio.create_task(conn.tool_execute(call, 5, sink))
    async with asyncio.timeout(5):
        while not any(frame.get("method") == "tool.execute" for frame in socket.sent):
            await asyncio.sleep(0.01)
    socket.received.put_nowait(
        {
            "jsonrpc": "2.0",
            "method": "tool.progress",
            "params": {"call_id": "c-ws2", "delta": "hello", "stream": "stdout"},
        }
    )
    async with asyncio.timeout(5):
        while not forwarded:
            await asyncio.sleep(0.01)
    request_id = next(f["id"] for f in socket.sent if f.get("method") == "tool.execute")
    socket.received.put_nowait(
        {"jsonrpc": "2.0", "id": request_id, "result": {"call_id": "c-ws2", "output": "done"}}
    )
    await task
    assert forwarded == ["hello"]


@pytest.mark.asyncio
async def test_older_executor_streams_nothing_and_rejects_background_before_dispatch(
    tmp_path: Path,
) -> None:
    router = _router({"$credential:svc.token": SECRET})
    executor = _ShellExecutor(workdir=tmp_path, legacy=True)
    released: list[str] = []

    async def sink(delta: str, stream: str | None) -> None:
        del stream
        released.append(delta)

    rejected = await _run(
        router,
        _bash("c6", "sleep 5; echo $TOKEN", run_in_background=True),
        executor,
        _registry(),
        output_chunk_callback=sink,
    )

    assert rejected.is_error is True
    assert rejected.metadata is not None
    assert rejected.metadata["code"] == "credential_masking_unavailable"
    assert executor.calls == []

    foreground = await _run(
        router, _bash("c7", "echo $TOKEN"), executor, _registry(), output_chunk_callback=sink
    )
    assert released == []
    assert SECRET not in foreground.output


@pytest.mark.asyncio
async def test_background_job_output_stays_masked_for_a_later_bash_output(
    tmp_path: Path,
) -> None:
    router = _router({"$credential:svc.token": SECRET})
    executor = _ShellExecutor(workdir=tmp_path)
    notices: list[dict[str, Any]] = []

    async def notice(status: dict[str, Any]) -> None:
        notices.append(status)

    set_background_shell_completion_callback(executor.shared, notice)
    registry = _registry()
    started = await _run(
        router,
        _bash(
            "c8",
            "sleep 0.4; echo late=$TOKEN; printf %s $TOKEN | base64",
            run_in_background=True,
            timeout=1,
        ),
        executor,
        registry,
    )
    assert started.metadata is not None
    shell_id = started.metadata["shell_id"]

    # The later call resolves no credential itself.
    output = ""
    for attempt in range(60):
        read = await _run(
            router,
            ToolCall(
                call_id=f"read-{attempt}", name="bash_output", arguments={"shell_id": shell_id}
            ),
            executor,
            registry,
        )
        output = read.output
        if (read.metadata or {}).get("status") == "completed":
            break
        await asyncio.sleep(0.1)

    assert f"late={PLACEHOLDER}" in output
    assert SECRET not in output
    assert _encoded() not in output
    assert notices
    assert SECRET not in notices[-1]["output_tail"]
    assert _encoded() not in notices[-1]["output_tail"]


def _handoff_context(
    control: ToolBackgroundControl, shared: dict[str, Any], chunks: list[str], completion: Any
) -> ToolExecutionContext:
    async def _chunk(text: str, _stream: str | None) -> None:
        chunks.append(text)

    return ToolExecutionContext(
        executor_handle=ExecutorHandle(executor_id="exec-a", executor_type="remote"),
        runtime_metadata={
            "runtime_access": {"conversation_id": "conv-1", "session_id": "s", "agent_id": "a"},
            "turn_id": "turn-1",
            "tool_call_id": "call-1",
            "background_shell_completion_callback": completion,
            SECRET_VALUES_KEY: [SECRET],
        },
        shared_runtime_metadata=shared,
        output_chunk_callback=_chunk,
        background_control=control,
    )


@pytest.mark.asyncio
async def test_secret_split_at_the_background_handoff_is_masked(tmp_path: Path) -> None:
    ready, release = tmp_path / "ready", tmp_path / "release"
    shared: dict[str, Any] = {}
    chunks: list[str] = []
    notices: list[dict[str, Any]] = []
    finished = asyncio.Event()

    async def completed(status: dict[str, Any]) -> None:
        notices.append(status)
        finished.set()

    control = ToolBackgroundControl()
    ctx = _handoff_context(control, shared, chunks, completed)
    cut = len(SECRET) // 2
    command = (
        f"printf 'a=%s' '{SECRET[:cut]}'; touch '{ready}'; "
        f"while [ ! -f '{release}' ]; do sleep 0.05; done; printf '%s z\\n' '{SECRET[cut:]}'"
    )
    task = asyncio.create_task(
        handle_bash({"command": command, "workdir": str(tmp_path), "timeout": 30_000}, ctx)
    )
    async with asyncio.timeout(5):
        while not (ready.exists() and control.supported):
            await asyncio.sleep(0.02)
    await asyncio.sleep(0.4)
    assert control.request() is ToolBackgroundRequestOutcome.ACCEPTED
    moved = await task
    release.touch()
    await asyncio.wait_for(finished.wait(), timeout=5)

    assert moved.metadata is not None
    shell_id = moved.metadata["shell_id"]
    read = await handle_bash_output({"shell_id": shell_id}, ctx)
    everything = "\n".join([moved.output, read.output, notices[-1]["output_tail"], *chunks])
    assert SECRET[:6] not in everything
    assert f"a={PLACEHOLDER} z" in read.output


@pytest.mark.asyncio
async def test_stopped_job_whose_pipe_stays_open_flushes_its_tail_as_truncated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(shell_module, "_PROCESS_KILL_WAIT_SECONDS", 0.2)
    monkeypatch.setattr(shell_module, "_SECRET_STREAM_DRAIN_SECONDS", 0.2)
    shared: dict[str, Any] = {}
    context = ToolExecutionContext(
        executor_handle=ExecutorHandle(executor_id="exec-a", executor_type="remote"),
        runtime_metadata={SECRET_VALUES_KEY: [SECRET]},
        shared_runtime_metadata=shared,
    )
    # A descendant in its own session keeps the output pipe open after the
    # job is stopped, so the readers never see end of stream.
    pidfile = tmp_path / "descendant.pid"
    command = f"printf 'a=%s' '{SECRET[:10]}'; setsid sleep 6 & echo $! > '{pidfile}'; sleep 30"
    started = await handle_bash(
        {
            "command": command,
            "workdir": str(tmp_path),
            "run_in_background": True,
            "timeout": 1,
        },
        context,
    )
    assert started.metadata is not None
    shell_id = started.metadata["shell_id"]

    try:
        await handle_bash_kill({"shell_id": shell_id}, context)
        read = await handle_bash_output({"shell_id": shell_id}, context)
    finally:
        with contextlib.suppress(OSError, ValueError):
            os.kill(int(pidfile.read_text()), signal.SIGKILL)

    assert (read.metadata or {}).get("status") == "completed"
    assert SECRET[:6] not in read.output
    assert PLACEHOLDER in read.output


@pytest.mark.asyncio
async def test_secret_values_reach_only_the_dispatched_call() -> None:
    router = _router({"$credential:svc.token": SECRET})
    executor = _ScriptedExecutor(ToolResult(output="ok"))
    call = _bash("c9", "true")

    await _run(router, call, executor, _registry())

    assert executor.calls[0].runtime_metadata[SECRET_VALUES_KEY] == [SECRET]
    assert SECRET_VALUES_KEY not in call.runtime_metadata
    assert SECRET not in json.dumps(call.model_dump(mode="json"))


async def _finalize(
    router: ToolRouter, call: ToolCall, result: ToolResult, *, marked: bool
) -> ToolResult:
    return await router.finalize_recovered_executor_result(
        result=result,
        tool_call=call,
        registered_tool=RegisteredTool(definition=BASH_TOOL),
        session=_session(),
        agent=_agent(),
        masked_at_source=marked,
    )


@pytest.mark.asyncio
async def test_marked_receipt_is_used_and_masked_with_the_live_call_values() -> None:
    router = _router({"$credential:svc.token": SECRET})
    executor = _ScriptedExecutor(ToolResult(output="ok"))
    call = _bash("c10", "echo $TOKEN")
    await _run(router, call, executor, _registry())

    receipt = ToolResult(output=f"built {PLACEHOLDER} and leaked {SECRET}")
    result = await _finalize(router, call, receipt, marked=True)

    assert SECRET not in result.output
    assert f"built {PLACEHOLDER}" in result.output


@pytest.mark.asyncio
async def test_marked_receipt_after_a_restart_keeps_the_executor_masked_content() -> None:
    router = _router({"$credential:svc.token": "rotated-value-synthetic"})
    receipt = ToolResult(output=f"value={PLACEHOLDER}", metadata={"detail": "kept"})

    result = await _finalize(router, _bash("c11", "echo $TOKEN"), receipt, marked=True)

    assert f"value={PLACEHOLDER}" in result.output
    assert result.metadata is not None and result.metadata["detail"] == "kept"


@pytest.mark.asyncio
async def test_unmarked_receipt_of_a_call_with_refs_is_withheld_but_keeps_typed_state() -> None:
    router = _router({"$credential:svc.token": SECRET})
    receipt = ToolResult(
        output=f"value={SECRET}",
        is_error=True,
        metadata={
            "code": "executor_shutdown",
            "execution_interrupted": True,
            "outcome_certainty": "unknown",
            "detail": SECRET,
        },
    )

    result = await _finalize(router, _bash("c12", "echo $TOKEN"), receipt, marked=False)

    assert SECRET not in json.dumps(result.model_dump(mode="json"))
    assert result.is_error is True
    assert result.metadata is not None
    assert result.metadata["code"] == "executor_shutdown"
    assert result.metadata["execution_interrupted"] is True
    assert result.metadata["outcome_certainty"] == "unknown"
    assert result.metadata["result_withheld"] is True


@pytest.mark.asyncio
async def test_unmarked_receipt_of_a_call_without_refs_is_not_withheld() -> None:
    router = _router({})

    result = await _finalize(
        router,
        ToolCall(call_id="c13", name="bash", arguments={"command": "echo hi"}),
        ToolResult(output="hi"),
        marked=False,
    )

    assert "hi" in result.output


@pytest.mark.asyncio
async def test_executor_marks_and_masks_its_reported_result_and_receipt() -> None:
    runner = ExecutorRunner(ExecutorConfig(executor_id="remote", controller_token="t"))
    ws = DummyWebSocket()
    await runner._handle_configure(ws, "cfg", {"enabled_tools": ["bash"], "config": {}})
    ws.sent.clear()

    await runner._handle_tool_execute(
        ws,
        "call-1",
        {
            "call_id": "call-1",
            "tool_name": "bash",
            "arguments": {"command": "echo $TOKEN", "env": {"TOKEN": SECRET}},
            "runtime_metadata": {
                **_contract_metadata(runner, "bash"),
                SECRET_VALUES_KEY: [SECRET],
            },
        },
    )

    result = ws.sent[-1]["result"]
    assert SECRET not in json.dumps(result)
    assert PLACEHOLDER in result["output"]
    assert result[MASKED_AT_SOURCE_KEY] is True
    retained = runner._completed_call_results["call-1"]
    assert SECRET not in json.dumps(retained)
    assert retained[MASKED_AT_SOURCE_KEY] is True


@pytest.mark.asyncio
async def test_an_error_that_quotes_a_long_value_carries_no_part_of_it() -> None:
    # Long enough to be cut by the limit for error texts.
    value = "synthetic-" * 60
    runner = ExecutorRunner(ExecutorConfig(executor_id="remote", controller_token="t"))
    ws = DummyWebSocket()
    await runner._handle_configure(ws, "cfg", {"enabled_tools": ["bash"], "config": {}})

    async def fails(arguments: dict[str, Any], context: object) -> ToolResult:
        del context
        raise ValueError(f"script failed: {arguments['command']} was not expected")

    runner._tool_handlers["bash"] = fails
    ws.sent.clear()

    await runner._handle_tool_execute(
        ws,
        "call-1",
        {
            "call_id": "call-1",
            "tool_name": "bash",
            "arguments": {"command": value},
            "runtime_metadata": {
                **_contract_metadata(runner, "bash"),
                SECRET_VALUES_KEY: [value],
            },
        },
    )

    result = ws.sent[-1]["result"]
    assert result["is_error"] is True
    assert result["output"] == (
        f"Tool execution failed: script failed: {PLACEHOLDER} was not expected"
    )


@pytest.mark.asyncio
async def test_executor_without_a_secret_list_sends_no_masked_marker_and_controller_withholds() -> (
    None
):
    # An older controller sent a resolved credential without ``secret_values``.
    runner = ExecutorRunner(ExecutorConfig(executor_id="remote", controller_token="t"))
    ws = DummyWebSocket()
    await runner._handle_configure(ws, "cfg", {"enabled_tools": ["bash"], "config": {}})
    ws.sent.clear()

    await runner._handle_tool_execute(
        ws,
        "call-1",
        {
            "call_id": "call-1",
            "tool_name": "bash",
            "arguments": {"command": "echo $TOKEN", "env": {"TOKEN": SECRET}},
            "runtime_metadata": _contract_metadata(runner, "bash"),
        },
    )

    receipt = runner._completed_call_results["call-1"]
    assert MASKED_AT_SOURCE_KEY not in receipt
    assert MASKED_AT_SOURCE_KEY not in ws.sent[-1]["result"]

    router = _router({"$credential:svc.token": SECRET})
    result = await _finalize(
        router,
        _bash("call-1", "echo $TOKEN"),
        ToolResult(output=receipt["output"], metadata=receipt["metadata"]),
        marked=receipt.get(MASKED_AT_SOURCE_KEY) is True,
    )
    assert SECRET not in result.output
    assert (result.metadata or {}).get("result_withheld") is True


@pytest.mark.asyncio
async def test_executor_with_an_explicitly_empty_secret_list_marks_its_receipt() -> None:
    runner = ExecutorRunner(ExecutorConfig(executor_id="remote", controller_token="t"))
    ws = DummyWebSocket()
    await runner._handle_configure(ws, "cfg", {"enabled_tools": ["bash"], "config": {}})

    await runner._handle_tool_execute(
        ws,
        "call-2",
        {
            "call_id": "call-2",
            "tool_name": "bash",
            "arguments": {"command": "echo hi"},
            "runtime_metadata": {**_contract_metadata(runner, "bash"), SECRET_VALUES_KEY: []},
        },
    )

    assert runner._completed_call_results["call-2"][MASKED_AT_SOURCE_KEY] is True


@pytest.mark.asyncio
async def test_router_always_tells_the_executor_which_values_it_resolved() -> None:
    router = _router({})
    executor = _ScriptedExecutor(ToolResult(output="ok"))

    await _run(
        router,
        ToolCall(call_id="c-e", name="bash", arguments={"command": "true"}),
        executor,
        _registry(),
    )

    assert executor.calls[0].runtime_metadata[SECRET_VALUES_KEY] == []


def test_a_whole_resolved_structure_with_short_leaves_is_masked_in_a_browser_result() -> None:
    credential = {"u": "ab12", "p": "cd34"}
    secrets = ResolvedSecrets()
    secrets.add(credential)
    result = ToolResult(
        output=json.dumps({"result": {"u": "ab12", "p": "cd34"}, "other": {"u": "ab12"}}),
        metadata={"echo": [{"u": "ab12", "p": "cd34"}], "pid": 7},
        structured_content={"result": {"p": "cd34", "u": "ab12"}},
    )

    masked = mask_tool_result(result, secrets)

    assert json.loads(masked.output) == {"result": PLACEHOLDER, "other": {"u": "ab12"}}
    assert masked.metadata == {"echo": [PLACEHOLDER], "pid": 7}
    assert masked.structured_content == {"result": PLACEHOLDER}


@pytest.mark.asyncio
async def test_resolved_dict_returned_by_browser_eval_does_not_reach_the_model() -> None:
    credential = {"u": "ab12", "p": "cd34"}
    eval_tool = ToolDefinition(
        name="browser_eval",
        description="eval",
        parameters={"type": "object", "properties": {}},
        source=ToolSource(type="local_mcp", server_name="browser", raw_tool_name="eval"),
    )
    router = _router({"$credential:svc.login": credential})
    executor = _ScriptedExecutor(ToolResult(output=json.dumps({"result": credential})))

    result = await _run(
        router,
        ToolCall(
            call_id="c-eval",
            name="browser_eval",
            arguments={
                "session_id": "s",
                "script": "(c) => c",
                "args": [{"value_ref": "$credential:svc.login"}],
            },
        ),
        executor,
        _registry(eval_tool),
    )

    assert executor.calls[0].arguments["args"] == [credential]
    assert "ab12" not in result.output
    assert "cd34" not in result.output
    assert PLACEHOLDER in result.output


class _BrowserStateCredentials(_Credentials):
    async def get_credential(self, credential_id: str, user_email: str) -> CredentialRecord:
        return CredentialRecord(
            credential_id=credential_id,
            user_email=user_email,
            kind="browser_storage_state",
            label="Site session",
            metadata={"origin": "https://example.org"},
        )


@pytest.mark.asyncio
async def test_browser_auth_state_values_are_masked_but_names_stay_readable() -> None:
    cookie = "sess-Kq71NcLp-synthetic"
    local_token = "ls-Pw93XzTe-synthetic"
    state = {
        "cookies": [
            {"name": "session", "value": cookie, "domain": "example.org"},
            {"name": "tz", "value": "UTC"},
        ],
        "origins": [
            {
                "origin": "https://example.org",
                "localStorage": [{"name": "auth", "value": local_token}],
            }
        ],
    }
    navigate = ToolDefinition(
        name="browser_navigate",
        description="navigate",
        parameters={"type": "object", "properties": {}},
        source=ToolSource(type="local_mcp", server_name="browser", raw_tool_name="navigate"),
    )
    router = ToolRouter(
        guardrails=_Guardrails(),
        non_bypassable_patterns=[],
        credentials_provider=_BrowserStateCredentials({"$credential:site.storage_state": state}),
    )
    executor = _ScriptedExecutor(
        ToolResult(output=f"cookies: session={cookie} tz=UTC; localStorage auth={local_token}")
    )

    result = await _run(
        router,
        ToolCall(
            call_id="c-state",
            name="browser_navigate",
            arguments={
                "url": "https://example.org/home",
                "auth_state_ref": "$credential:site.storage_state",
            },
        ),
        executor,
        _registry(navigate),
    )

    assert executor.calls[0].arguments["auth_state"] == state
    assert {cookie, local_token} <= set(executor.calls[0].runtime_metadata[SECRET_VALUES_KEY])
    assert cookie not in result.output
    assert local_token not in result.output
    assert "session=" in result.output
    assert "tz=UTC" in result.output


def _stream_masks(secret: str = SECRET) -> shell_module._StreamMasks:
    return shell_module._StreamMasks([secret])


def test_stream_masks_flush_an_unfinished_stream_as_truncated_exactly_once() -> None:
    masks = _stream_masks()
    released = masks.feed("stdout", "a=" + SECRET[:10])

    released += masks.close(["stdout"])
    released += masks.close(["stdout"])

    assert SECRET[:6] not in released
    assert released == f"a={PLACEHOLDER}"


def test_stream_masks_close_releases_nothing_for_a_stream_that_reached_eof() -> None:
    masks = _stream_masks()
    released = masks.feed("stdout", "plain ")
    released += masks.end_of_stream("stdout")

    assert masks.close(["stdout"]) == ""
    assert released == "plain "


@pytest.mark.asyncio
async def test_cancelled_finalizer_then_a_second_finalizer_does_not_release_a_prefix(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(shell_module, "_SECRET_STREAM_DRAIN_SECONDS", 0.2)
    manager = shell_module._BackgroundShellManager()
    process = await asyncio.create_subprocess_exec(
        "bash",
        "-c",
        f"printf 'a=%s' '{SECRET[:10]}'; sleep 30",
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        start_new_session=True,
    )
    session = await manager.start(
        shell_id="s1",
        command="x",
        description=None,
        cwd=str(tmp_path),
        process=process,
        masks=_stream_masks(),
    )
    await asyncio.sleep(0.4)
    try:
        # Holding the buffer lock parks the first finalizer after it cancelled the
        # readers and before it flushes.
        await session.lock.acquire()
        first = asyncio.create_task(manager._finalize_session(session))
        await asyncio.sleep(0.6)
        assert all(reader.done() for reader in session.readers[:2])
        first.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await first
        session.lock.release()
        await manager._finalize_session(session)
    finally:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, signal.SIGKILL)

    chunk, *_ = await session.snapshot(0)
    assert SECRET[:6] not in chunk
    assert PLACEHOLDER in chunk


@pytest.mark.asyncio
async def test_read_error_in_the_middle_of_a_secret_prefix_does_not_release_it(
    tmp_path: Path,
) -> None:
    manager = shell_module._BackgroundShellManager()

    class _FailingStream:
        def __init__(self) -> None:
            self.reads = 0

        async def read(self, _size: int) -> bytes:
            self.reads += 1
            if self.reads == 1:
                return ("a=" + SECRET[:10]).encode()
            raise ConnectionResetError("pipe broke")

    class _Process:
        pid = 0
        returncode = 0
        stdout = _FailingStream()
        stderr = None

        async def wait(self) -> int:
            return 0

    session = await manager.start(
        shell_id="s2",
        command="x",
        description=None,
        cwd=str(tmp_path),
        process=_Process(),  # type: ignore[arg-type]
        masks=_stream_masks(),
    )
    async with asyncio.timeout(5):
        await session.done.wait()

    chunk, *_ = await session.snapshot(0)
    assert SECRET[:6] not in chunk
    assert PLACEHOLDER in chunk


def test_json_output_with_a_duplicate_key_is_masked_as_plain_text() -> None:
    document = '{"a":"' + SECRET + '","a":"x"}'

    masked = mask_tool_result(ToolResult(output=document), [SECRET])

    assert SECRET not in masked.output
    assert PLACEHOLDER in masked.output


def test_structured_content_equal_to_a_resolved_structure_is_omitted_not_a_string() -> None:
    credential = {"u": "ab12", "p": "cd34"}
    secrets = ResolvedSecrets()
    secrets.add(credential)

    masked = mask_tool_result(
        ToolResult(output=json.dumps(credential), structured_content={"p": "cd34", "u": "ab12"}),
        secrets,
    )

    assert masked.structured_content is None
    assert masked.output == json.dumps(PLACEHOLDER)
    ToolResult.model_validate(masked.model_dump())


def test_ambiguous_json_with_a_structured_credential_is_withheld() -> None:
    credential = {"u": "ab12", "p": "cd34"}
    secrets = ResolvedSecrets()
    secrets.add(credential)
    document = (
        '{\n  "meta": {"k": 1, "k": 2},\n  "login": {\n    "u": "ab12",\n    "p": "cd34"\n  }\n}'
    )

    masked = mask_tool_result(
        ToolResult(output=document, structured_content={"login": credential}), secrets
    )

    assert "ab12" not in masked.output
    assert "cd34" not in masked.output
    assert masked.output == AMBIGUOUS_JSON_WITHHELD
    assert masked.structured_content is None
