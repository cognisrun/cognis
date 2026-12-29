"""Controller captcha solving: route, binding, limits, cancellation and transports."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import io
import json
import logging
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from PIL import Image
from websockets.asyncio.client import connect
from websockets.asyncio.server import serve

from cognis.core import captcha_solving
from cognis.core.captcha_solving import CaptchaSolveBindings, CaptchaSolver
from cognis.executor.runner import ExecutorRunner
from cognis.executor.tool_definitions_runtime import WEB_FETCH_TOOL
from cognis.models.captcha import (
    CAPTCHA_BINDING_KEY,
    CAPTCHA_MAX_IMAGE_BYTES,
    CAPTCHA_MAX_SOLVES_PER_CALL,
    CAPTCHA_SOLVE_RPC_KEY,
)
from cognis.models.tool import (
    ExecutorCapabilities,
    ExecutorConfig,
    ExecutorHandle,
    ToolCall,
)
from cognis.models.usage import UsageAttribution
from cognis.ownership import SYSTEM_USER_EMAIL
from cognis.providers.circuit_breaker import CircuitBreaker
from cognis.providers.executor.in_process import InProcessExecutorConnection
from cognis.providers.executor.websocket import WebSocketExecutorConnection
from cognis.providers.llm.route_store import InferenceRouteStore
from cognis.providers.llm.routing import route_chain
from cognis.providers.llm.usage_attribution import ATTRIBUTION_KEY
from cognis.store.database import create_engine, create_session_factory
from cognis.store.models import Base, User
from cognis.store.queries import upsert_model_routing, upsert_setting
from cognis.tools.registry import RegisteredTool, ToolExecutionContext, ToolRegistry

_INSTRUCTION = "Select all images with fire hydrants"


def _png(width: int = 90, height: int = 90) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), (40, 120, 200)).save(buffer, format="PNG")
    return buffer.getvalue()


def _grid_request(**overrides: Any) -> dict[str, Any]:
    return {
        "kind": "grid",
        "image_b64": base64.b64encode(_png()).decode("ascii"),
        "mime": "image/png",
        "instruction": _INSTRUCTION,
        "grid": {"rows": 3, "cols": 3},
        "provider": "recaptcha",
        **overrides,
    }


def _web_call(call_id: str = "call-1", name: str = "web_fetch", **runtime: Any) -> ToolCall:
    return ToolCall(
        call_id=call_id,
        name=name,
        arguments={"url": "https://example.org"},
        runtime_metadata={
            "turn_id": "turn-1",
            "runtime_access": {
                "user_email": "alice@example.com",
                "session_id": "session-1",
                "conversation_id": "conversation-1",
                "agent_id": "agent-1",
                "project_id": "project-1",
            },
            **runtime,
        },
    )


class _FakeLLM:
    """Records routed generate calls and answers with prepared model output."""

    def __init__(self, *answers: str | Exception) -> None:
        self.answers = list(answers)
        self.calls: list[dict[str, Any]] = []
        self.started = asyncio.Event()
        self.block = False
        self.cancelled = False

    async def generate(self, messages: list[dict[str, Any]], **kwargs: Any) -> dict[str, Any]:
        self.calls.append({"messages": messages, **kwargs})
        self.started.set()
        if self.block:
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                self.cancelled = True
                raise
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return {
            "choices": [{"message": {"content": answer}}],
            "_cognis_inference": {"model": "vision-1", "provider_id": "provider-1"},
        }


class _EnabledSolver(CaptchaSolver):
    """Solver whose setting is on, without a settings database."""

    async def enabled(self) -> bool:
        return True


async def _bound(
    llm: _FakeLLM, *, bindings: CaptchaSolveBindings | None = None, call: ToolCall | None = None
) -> tuple[CaptchaSolveBindings, CaptchaSolver, dict[str, Any]]:
    bindings = bindings or CaptchaSolveBindings()
    solver = _EnabledSolver(llm, session_factory=None)
    call = call or _web_call()
    dispatched = await bindings.bind(solver, call, call_id=call.call_id)
    binding = dispatched.runtime_metadata[CAPTCHA_BINDING_KEY]
    return bindings, solver, {"call_id": call.call_id, "binding_id": binding["binding_id"]}


def test_captcha_route_inherits_attachment_analysis() -> None:
    assert route_chain("captcha_solving") == ("captcha_solving", "attachment_analysis")


@pytest.mark.asyncio
async def test_unconfigured_captcha_route_uses_the_attachment_analysis_model(
    tmp_path: Path,
) -> None:
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path}/routing.db")
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        factory = create_session_factory(engine)
        async with factory() as session:
            session.add_all([User(email=SYSTEM_USER_EMAIL), User(email="alice@example.com")])
            await session.flush()
            await upsert_model_routing(
                session,
                task_type="attachment_analysis",
                provider_id=None,
                model="vision-general",
                owner_email=SYSTEM_USER_EMAIL,
            )
            await session.commit()
        store = InferenceRouteStore(factory)

        inherited = await store.role("captcha_solving", "alice@example.com")
        async with factory() as session:
            await upsert_model_routing(
                session,
                task_type="captcha_solving",
                provider_id=None,
                model="vision-captcha",
                owner_email=SYSTEM_USER_EMAIL,
            )
            await session.commit()
        configured = await store.role("captcha_solving", "alice@example.com")
    finally:
        await engine.dispose()

    assert inherited is not None and inherited.model == "vision-general"
    assert configured is not None and configured.model == "vision-captcha"


@pytest.mark.asyncio
async def test_bound_call_is_solved_for_its_own_user_and_turn(
    caplog: pytest.LogCaptureFixture,
) -> None:
    llm = _FakeLLM('{"tiles": [4, 0, 9, 4, "2"]}')
    bindings, solver, binding = await _bound(llm)
    caplog.set_level(logging.DEBUG)

    # Identity fields in the executor's request carry no authority.
    result = await bindings.solve(
        solver,
        {**_grid_request(), **binding, "user_email": "mallory@example.com", "turn_id": "x"},
    )

    assert result == {"ok": True, "tiles": [0, 2, 4], "points": None, "text": None, "error": None}
    [call] = llm.calls
    assert call["task_type"] == "captcha_solving"
    assert call["acting_user_email"] == "alice@example.com"
    attribution = call[ATTRIBUTION_KEY]
    assert isinstance(attribution, UsageAttribution)
    assert attribution.purpose == "captcha_solving"
    assert attribution.identity.usage_subject_id == "alice@example.com"
    assert attribution.resources is not None
    assert (
        attribution.resources.session_id,
        attribution.resources.conversation_id,
        attribution.resources.turn_id,
        attribution.resources.agent_id,
        attribution.resources.project_id,
    ) == ("session-1", "conversation-1", "turn-1", "agent-1", "project-1")
    image_url = call["messages"][1]["content"][1]["image_url"]["url"]
    assert image_url.startswith("data:image/png;base64,")
    # Logs carry IDs and outcomes, never the page text, the image or the answer.
    logged = " ".join(
        f"{record.getMessage()} {getattr(record, 'extra_data', '')}" for record in caplog.records
    )
    assert "captcha solve finished" in logged
    assert _INSTRUCTION not in logged
    assert "fire hydrants" not in logged
    assert image_url.split(",", 1)[1][:40] not in logged
    assert '"tiles"' not in logged


@pytest.mark.asyncio
async def test_requests_without_the_live_binding_of_the_call_are_rejected() -> None:
    llm = _FakeLLM()
    bindings, solver, binding = await _bound(llm)
    other_connection, _, other = await _bound(llm, call=_web_call("call-2"))

    wrong_token = await bindings.solve(solver, {**_grid_request(), **binding, "binding_id": "x"})
    unknown_call = await bindings.solve(solver, {**_grid_request(), **binding, "call_id": "nope"})
    # A binding issued on another connection is not valid on this one.
    elsewhere = await bindings.solve(solver, {**_grid_request(), **other})
    bindings.release(binding["call_id"])
    released = await bindings.solve(solver, {**_grid_request(), **binding})

    assert {result["error"] for result in (wrong_token, unknown_call, elsewhere, released)} == {
        "binding_invalid"
    }
    assert llm.calls == []
    del other_connection


@pytest.mark.asyncio
async def test_only_captcha_capable_calls_with_an_identity_get_a_binding() -> None:
    bindings = CaptchaSolveBindings()
    solver = _EnabledSolver(_FakeLLM(), session_factory=None)
    forged = {CAPTCHA_BINDING_KEY: {"binding_id": "chosen-by-caller"}}

    read_only = await bindings.bind(
        solver, _web_call(name="browser_open", read_only_required=True), call_id="c0"
    )
    shell = await bindings.bind(solver, _web_call(name="bash", **forged), call_id="c1")
    anonymous = await bindings.bind(
        solver, ToolCall(call_id="c2", name="web_fetch", runtime_metadata=forged), call_id="c2"
    )
    browser = await bindings.bind(solver, _web_call(name="browser_open", **forged), call_id="c3")
    without_solver = await bindings.bind(None, _web_call(), call_id="c4")

    # Solving clicks and types on the site, so a read-only call never gets one.
    assert CAPTCHA_BINDING_KEY not in read_only.runtime_metadata
    assert CAPTCHA_BINDING_KEY not in shell.runtime_metadata
    assert CAPTCHA_BINDING_KEY not in anonymous.runtime_metadata
    assert CAPTCHA_BINDING_KEY not in without_solver.runtime_metadata
    issued = browser.runtime_metadata[CAPTCHA_BINDING_KEY]["binding_id"]
    assert issued != "chosen-by-caller" and len(issued) >= 32


@pytest.mark.asyncio
async def test_the_disabled_setting_issues_no_binding(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path}/settings.db")
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        factory = create_session_factory(engine)
        async with factory() as session:
            session.add(User(email="admin@example.com"))
            await session.commit()
        solver = CaptchaSolver(_FakeLLM(), factory)
        bindings = CaptchaSolveBindings()
        enabled_by_default = await bindings.bind(solver, _web_call(), call_id="c1")
        async with factory() as session:
            await upsert_setting(
                session,
                key="web.captcha_solving_enabled",
                value=False,
                category="web",
                updated_by="admin@example.com",
            )
            await session.commit()
        disabled = await bindings.bind(solver, _web_call("c2"), call_id="c2")
    finally:
        await engine.dispose()

    assert CAPTCHA_BINDING_KEY in enabled_by_default.runtime_metadata
    assert CAPTCHA_BINDING_KEY not in disabled.runtime_metadata


@pytest.mark.asyncio
async def test_a_call_gets_at_most_eight_solves() -> None:
    llm = _FakeLLM(*(['{"tiles": [1]}'] * CAPTCHA_MAX_SOLVES_PER_CALL))
    bindings, solver, binding = await _bound(llm)

    results = [
        await bindings.solve(solver, {**_grid_request(), **binding})
        for _ in range(CAPTCHA_MAX_SOLVES_PER_CALL + 1)
    ]

    assert [result["ok"] for result in results] == [True] * CAPTCHA_MAX_SOLVES_PER_CALL + [False]
    assert results[-1]["error"] == "budget_exhausted"
    assert len(llm.calls) == CAPTCHA_MAX_SOLVES_PER_CALL


@pytest.mark.asyncio
async def test_invalid_model_output_is_asked_again_once() -> None:
    llm = _FakeLLM("I think tile 4", '{"tiles": "four"}', '{"tiles": [4]}')
    bindings, solver, binding = await _bound(llm)

    failed = await bindings.solve(solver, {**_grid_request(), **binding})
    repaired_llm = _FakeLLM("no json here", '{"tiles": [4]}')
    repaired_bindings, repaired_solver, repaired_binding = await _bound(repaired_llm)
    repaired = await repaired_bindings.solve(
        repaired_solver, {**_grid_request(), **repaired_binding}
    )

    assert failed == {
        "ok": False,
        "tiles": None,
        "points": None,
        "text": None,
        "error": "invalid_model_output",
    }
    assert len(llm.calls) == 2
    assert repaired["tiles"] == [4]
    retry_messages = repaired_llm.calls[1]["messages"]
    assert retry_messages[-2] == {"role": "assistant", "content": "no json here"}
    assert "JSON" in retry_messages[-1]["content"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("overrides", "error"),
    [
        (
            {"image_b64": base64.b64encode(b"\0" * (CAPTCHA_MAX_IMAGE_BYTES + 1)).decode()},
            "image_too_large",
        ),
        ({"mime": "image/jpeg"}, "unsupported_image"),
        ({"mime": "image/gif"}, "unsupported_image"),
        ({"image_b64": "not base64!"}, "invalid_request"),
        ({"instruction": "x" * 501}, "invalid_request"),
        ({"grid": {"rows": 3, "cols": 30}}, "invalid_request"),
        ({"kind": "audio"}, "invalid_request"),
    ],
)
async def test_unusable_requests_never_reach_the_model(
    overrides: dict[str, Any], error: str
) -> None:
    llm = _FakeLLM()
    bindings, solver, binding = await _bound(llm)

    result = await bindings.solve(solver, {**_grid_request(**overrides), **binding})

    assert (result["ok"], result["error"]) == (False, error)
    assert llm.calls == []


@pytest.mark.asyncio
async def test_points_are_clamped_into_the_image_and_text_is_bounded() -> None:
    llm = _FakeLLM('{"points": [[-5, 40.5], [500, 89.9]]}', '{"text": " W7K2 "}')
    bindings, solver, binding = await _bound(llm)
    request = _grid_request(kind="points", grid=None, provider="hcaptcha")

    points = await bindings.solve(solver, {**request, **binding})
    text = await bindings.solve(solver, {**request, "kind": "text", **binding})

    assert points["points"] == [[0.0, 40.5], [89.0, 89.0]]
    assert text["text"] == "W7K2"


@pytest.mark.asyncio
async def test_model_errors_and_timeouts_answer_with_a_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    llm = _FakeLLM(RuntimeError("provider down"))
    bindings, solver, binding = await _bound(llm)
    error = await bindings.solve(solver, {**_grid_request(), **binding})

    slow = _FakeLLM()
    slow.block = True
    monkeypatch.setattr(captcha_solving, "CAPTCHA_SOLVE_TIMEOUT_SECONDS", 0.05)
    slow_bindings, slow_solver, slow_binding = await _bound(slow)
    timeout = await slow_bindings.solve(slow_solver, {**_grid_request(), **slow_binding})

    assert error["error"] == "model_error"
    assert timeout["error"] == "timeout"
    assert slow.cancelled


@pytest.mark.asyncio
async def test_ending_the_tool_call_cancels_its_solve() -> None:
    llm = _FakeLLM()
    llm.block = True
    bindings, solver, binding = await _bound(llm)
    solving = asyncio.create_task(bindings.solve(solver, {**_grid_request(), **binding}))
    await llm.started.wait()

    concurrent = await bindings.solve(solver, {**_grid_request(), **binding})
    bindings.release(binding["call_id"])

    with pytest.raises(asyncio.CancelledError):
        await solving
    assert concurrent["error"] == "busy"
    assert llm.cancelled


@pytest.mark.asyncio
async def test_websocket_executor_cancel_stops_one_request() -> None:
    llm = _FakeLLM()
    llm.block = True
    connection = WebSocketExecutorConnection(
        ws=AsyncMock(), executor_id="executor-1", capabilities=ExecutorCapabilities()
    )
    connection._send_rpc_message = AsyncMock()  # type: ignore[method-assign]
    bindings, solver, binding = await _bound(llm, bindings=connection._captcha_bindings)
    connection.register_captcha_solver(solver)
    answering = asyncio.create_task(
        connection._answer_captcha_solve("request-1", {**_grid_request(), **binding})
    )
    await llm.started.wait()

    connection._captcha_solve_tasks["request-1"].cancel()

    with pytest.raises(asyncio.CancelledError):
        await answering
    assert llm.cancelled
    connection._send_rpc_message.assert_not_awaited()
    del bindings


@pytest.mark.asyncio
async def test_controller_cancel_revokes_the_binding_before_the_executor_answers() -> None:
    llm = _FakeLLM()
    llm.block = True
    connection = WebSocketExecutorConnection(
        ws=AsyncMock(), executor_id="executor-1", capabilities=ExecutorCapabilities()
    )
    unacknowledged = asyncio.Event()

    async def silent_rpc_call(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        await unacknowledged.wait()
        return {}

    connection.rpc_call = silent_rpc_call  # type: ignore[method-assign]
    bindings, solver, binding = await _bound(llm, bindings=connection._captcha_bindings)
    solving = asyncio.create_task(bindings.solve(solver, {**_grid_request(), **binding}))
    await llm.started.wait()

    cancelling = asyncio.create_task(connection.cancel_call(binding["call_id"]))
    with pytest.raises(asyncio.CancelledError):
        await solving
    after_cancel = await bindings.solve(solver, {**_grid_request(), **binding})

    assert not cancelling.done()
    assert after_cancel["error"] == "binding_invalid"
    unacknowledged.set()
    await cancelling


class _GatedSolver(_EnabledSolver):
    """Holds the setting read until the test lets it finish."""

    def __init__(self, llm: _FakeLLM) -> None:
        super().__init__(llm, session_factory=None)
        self.reading = asyncio.Event()
        self.proceed = asyncio.Event()

    async def enabled(self) -> bool:
        self.reading.set()
        await self.proceed.wait()
        return True


@pytest.mark.asyncio
async def test_an_in_process_call_closed_while_binding_never_runs() -> None:
    ran: list[str] = []

    async def handler(arguments: dict[str, Any], context: ToolExecutionContext) -> str:
        del arguments, context
        ran.append("handler")
        return "ran"

    registry = ToolRegistry()
    registry.register(RegisteredTool(definition=WEB_FETCH_TOOL, handler=handler))
    assert WEB_FETCH_TOOL.descriptor is not None
    connection = InProcessExecutorConnection(
        ExecutorHandle(executor_id="in-process-1", executor_type="in_process"),
        registry,
        CircuitBreaker(failure_threshold=5, recovery_timeout=30.0),
    )
    solver = _GatedSolver(_FakeLLM())
    connection.register_captcha_solver(solver)
    call = _web_call("call-c", tool_contract_hash=WEB_FETCH_TOOL.descriptor.schema_hash)
    executing = asyncio.create_task(connection.tool_execute(call))
    await solver.reading.wait()

    await connection.close()
    solver.proceed.set()
    result = await executing

    assert (result.is_error, result.output) == (True, "Executor connection is closed.")
    assert ran == []
    assert connection._captcha_bindings._bindings == {}


async def _captcha_tool(arguments: dict[str, Any], context: ToolExecutionContext) -> dict[str, Any]:
    del arguments
    solve = context.runtime_metadata.get(CAPTCHA_SOLVE_RPC_KEY)
    return {
        "binding_visible": CAPTCHA_BINDING_KEY in context.runtime_metadata,
        "answer": await solve(_grid_request()) if callable(solve) else None,
    }


@pytest.mark.asyncio
async def test_in_process_tools_get_a_solve_callable_bound_to_their_call() -> None:
    llm = _FakeLLM('{"tiles": [8]}')
    registry = ToolRegistry()
    registry.register(RegisteredTool(definition=WEB_FETCH_TOOL, handler=_captcha_tool))
    assert WEB_FETCH_TOOL.descriptor is not None
    contract = {"tool_contract_hash": WEB_FETCH_TOOL.descriptor.schema_hash}
    connection = InProcessExecutorConnection(
        ExecutorHandle(executor_id="in-process-1", executor_type="in_process"),
        registry,
        CircuitBreaker(failure_threshold=5, recovery_timeout=30.0),
    )

    without_solver = await connection.tool_execute(_web_call("call-a", **contract))
    connection.register_captcha_solver(_EnabledSolver(llm, session_factory=None))
    with_solver = await connection.tool_execute(_web_call("call-b", **contract))

    assert json.loads(without_solver.output) == {"binding_visible": False, "answer": None}
    assert json.loads(with_solver.output) == {
        "binding_visible": False,
        "answer": {"ok": True, "tiles": [8], "points": None, "text": None, "error": None},
    }
    assert llm.calls[0]["acting_user_email"] == "alice@example.com"
    # The binding ends with the call.
    assert connection._captcha_bindings._bindings == {}


class _ServerSocket:
    """The Starlette WebSocket surface the controller connection uses, over websockets."""

    def __init__(self, ws: Any) -> None:
        self._ws = ws

    async def send_json(self, data: Any) -> None:
        await self._ws.send(json.dumps(data))

    async def send_text(self, text: str) -> None:
        await self._ws.send(text)

    async def receive_json(self) -> Any:
        return json.loads(await self._ws.recv())

    async def close(self, code: int = 1000, reason: str = "") -> None:
        await self._ws.close(code, reason)


@contextlib.asynccontextmanager
async def _executor_link(
    llm: _FakeLLM, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[WebSocketExecutorConnection]:
    """A real executor runner connected to a controller connection over a socket."""
    monkeypatch.setenv("COGNIS_PTC_STATE_PATH", str(tmp_path / "state-ledger.json"))
    executor_id = uuid.uuid4().hex
    controller: asyncio.Future[WebSocketExecutorConnection] = (
        asyncio.get_running_loop().create_future()
    )
    closed = asyncio.Event()

    async def controller_endpoint(ws: Any) -> None:
        connection = WebSocketExecutorConnection(
            ws=_ServerSocket(ws), executor_id=executor_id, capabilities=ExecutorCapabilities()
        )
        connection.register_captcha_solver(_EnabledSolver(llm, session_factory=None))
        connection.start_receiver()
        controller.set_result(connection)
        await closed.wait()
        await connection.close()

    runner = ExecutorRunner(ExecutorConfig(executor_id=executor_id, controller_token="token"))
    runner._configured = True
    runner._runtime_state = "active"
    runner._tool_handlers["web_fetch"] = _captcha_tool
    async with serve(controller_endpoint, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        ws = await connect(f"ws://127.0.0.1:{port}")
        runner._current_ws = ws
        message_task = asyncio.create_task(runner._message_loop(ws))
        try:
            yield await asyncio.wait_for(controller, timeout=5)
        finally:
            closed.set()
            await ws.close()
            await asyncio.gather(message_task, return_exceptions=True)


@pytest.mark.asyncio
async def test_websocket_round_trip_from_executor_tool_to_controller_model(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    llm = _FakeLLM('{"tiles": [2, 6]}')
    async with _executor_link(llm, tmp_path, monkeypatch) as connection:
        result = await asyncio.wait_for(connection.tool_execute(_web_call("call-ws")), timeout=20)

    assert not result.is_error, result.output
    assert json.loads(result.output) == {
        "binding_visible": False,
        "answer": {"ok": True, "tiles": [2, 6], "points": None, "text": None, "error": None},
    }
    [call] = llm.calls
    assert call[ATTRIBUTION_KEY].resources.turn_id == "turn-1"
    assert connection._captcha_bindings._bindings == {}


@pytest.mark.asyncio
async def test_cancelling_a_websocket_tool_call_cancels_its_solve_and_keeps_the_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    llm = _FakeLLM()
    llm.block = True
    async with _executor_link(llm, tmp_path, monkeypatch) as connection:
        executing = asyncio.create_task(connection.tool_execute(_web_call("call-1")))
        await asyncio.wait_for(llm.started.wait(), timeout=20)

        executing.cancel()
        await asyncio.gather(executing, return_exceptions=True)
        llm.block = False
        llm.answers.append('{"tiles": [5]}')
        second = await asyncio.wait_for(connection.tool_execute(_web_call("call-2")), timeout=20)

    assert llm.cancelled
    assert json.loads(second.output)["answer"]["tiles"] == [5]
    assert connection._captcha_bindings._bindings == {}


class _HeldSocket:
    """Executor-side socket whose first send waits until the test releases it."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.release = asyncio.Event()
        self.hold_next = True
        self.closed = False

    async def send(self, payload: str) -> None:
        if self.hold_next:
            self.hold_next = False
            await self.release.wait()
        self.sent.append(json.loads(payload))

    async def close(self, code: int = 1000, reason: str = "") -> None:
        del code, reason
        self.closed = True


@pytest.mark.asyncio
async def test_a_captcha_request_still_queued_when_the_tool_gives_up_is_never_sent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("COGNIS_PTC_STATE_PATH", str(tmp_path / "state-ledger.json"))
    runner = ExecutorRunner(ExecutorConfig(executor_id="executor-1", controller_token="token"))
    ws = _HeldSocket()
    earlier = asyncio.create_task(runner._send_ws(ws, json.dumps({"method": "tool.output"})))
    await asyncio.sleep(0)
    solving = asyncio.create_task(
        runner._call_controller_captcha_solve(
            ws, {**_grid_request(), "call_id": "call-1", "binding_id": "token"}
        )
    )
    await asyncio.sleep(0.05)

    solving.cancel()
    with pytest.raises(asyncio.CancelledError):
        await solving
    ws.release.set()
    await earlier
    await asyncio.sleep(0.05)

    # Neither the image nor a cancel notice for it went out, and the connection lives.
    assert [frame.get("method") for frame in ws.sent] == ["tool.output"]
    assert not ws.closed
    assert runner._pending_captcha_rpcs == {}


@pytest.mark.asyncio
async def test_an_abandoned_image_transfer_that_cannot_finish_retires_its_connection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from cognis.executor import runner as runner_module

    monkeypatch.setenv("COGNIS_PTC_STATE_PATH", str(tmp_path / "state-ledger.json"))
    monkeypatch.setattr(runner_module, "_CAPTCHA_ABANDONED_SEND_SECONDS", 0.2)
    runner = ExecutorRunner(ExecutorConfig(executor_id="executor-1", controller_token="token"))
    ws = _HeldSocket()
    solving = asyncio.create_task(
        runner._call_controller_captcha_solve(
            ws, {**_grid_request(), "call_id": "call-1", "binding_id": "token"}
        )
    )
    await asyncio.sleep(0.05)

    solving.cancel()
    with pytest.raises(asyncio.CancelledError):
        await solving
    await asyncio.wait_for(asyncio.gather(*runner._terminal_send_tasks), timeout=5)

    # The stuck transfer was cut instead of outliving the tool; no notice followed.
    assert ws.sent == []
    assert ws.closed
