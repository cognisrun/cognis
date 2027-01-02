"""Controllers with the real executor endpoint on one database, and a scripted executor.

Only the network is replaced: the executor's socket, and the bridge between controllers.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

from starlette.websockets import WebSocketDisconnect

from cognis.api.executor_ws import handle_executor_websocket
from cognis.core.executor_connection_ownership import ExecutorConnectionOwnership
from cognis.core.harness_preparation import HarnessPreparation
from cognis.models.executor_inference import resolve_executor_local_inference_config
from cognis.ownership import SYSTEM_USER_EMAIL
from cognis.providers.executor.websocket import WebSocketExecutorProvider
from cognis.providers.llm.harness_contracts import HARNESS_PROTOCOL
from cognis.providers.llm.inference_router import InferenceRouter
from cognis.providers.memory.backends import MemoryBackends
from cognis.store.models import ExecutorRow, LLMProvider, User
from cognis.store.queries import create_executor, get_executor_row

EXECUTOR = "exec-1"


def runtime_status(state: str = "absent", **values: Any) -> dict[str, Any]:
    return {
        "state": state,
        "version": "2.1.0" if state == "ready" else None,
        "error_code": None,
        "live_sessions": 0,
        "max_sessions": 8,
        **values,
    }


class ScriptedExecutor:
    """An executor process: it answers RPCs and can send heartbeats."""

    def __init__(
        self,
        executor_id: str = EXECUTOR,
        *,
        harness: bool = True,
        runtimes: dict[str, Any] | None = None,
        without_local_inference: bool = True,
        executor_mode: str | None = None,
    ) -> None:
        self.executor_id = executor_id
        # What the host set in COGNIS_EXECUTOR_MODE; None for an executor that predates it.
        self.executor_mode = executor_mode
        self.harness = harness
        # False for an executor that needs local inference on for harness sessions.
        self.without_local_inference = without_local_inference
        self.runtimes = runtimes or {"claude_code": runtime_status()}
        self.tools: list[str] = []
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.prepare: Callable[[dict[str, Any]], Any] = lambda _params: runtime_status("ready")
        # The last item of every inference stream.
        self.inference_result: dict[str, Any] = {}
        self._frames: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        self.configured = asyncio.Event()
        self._answers: set[asyncio.Task[None]] = set()

    def count(self, method: str) -> int:
        return sum(1 for name, _ in self.calls if name == method)

    def ready(self) -> dict[str, Any]:
        params: dict[str, Any] = {"token": self.executor_id, "platform": {"os": "linux"}}
        if self.harness:
            params |= {"harness_protocol": HARNESS_PROTOCOL, "harness_runtimes": self.runtimes}
            if self.without_local_inference:
                params["harness_without_local_inference"] = True
        if self.executor_mode is not None:
            params["executor_mode"] = self.executor_mode
        return {"jsonrpc": "2.0", "id": "ready", "method": "executor.ready", "params": params}

    def heartbeat(self, runtimes: dict[str, Any] | None = None) -> None:
        if runtimes is not None:
            self.runtimes = runtimes
        params = {"harness_runtimes": self.runtimes} if self.harness else {}
        self._frames.put_nowait(
            {"jsonrpc": "2.0", "method": "executor.heartbeat", "params": params}
        )

    def disconnect(self) -> None:
        self._frames.put_nowait(None)

    # The Starlette side of the socket.
    async def accept(self) -> None:
        self._frames.put_nowait(self.ready())

    async def receive_json(self) -> dict[str, Any]:
        frame = await self._frames.get()
        if frame is None:
            raise WebSocketDisconnect(code=1000)
        return frame

    async def send_json(self, frame: dict[str, Any]) -> None:
        if "method" not in frame:
            return
        method, params = frame["method"], frame.get("params") or {}
        self.calls.append((method, params))
        task = asyncio.create_task(self._answer(frame.get("id"), method, params))
        self._answers.add(task)
        task.add_done_callback(self._answers.discard)

    async def send_text(self, text: str) -> None:
        import json

        await self.send_json(json.loads(text))

    async def close(self, code: int = 1000, reason: str | None = None) -> None:
        self.disconnect()

    async def _answer(self, request_id: Any, method: str, params: dict[str, Any]) -> None:
        if request_id is None:
            return
        reply: dict[str, Any] = {"jsonrpc": "2.0", "id": request_id}
        if method == "executor.configure":
            reply["result"] = self._configure(params)
            self.configured.set()
        elif method == "harness.prepare":
            result = self.prepare(params)
            if asyncio.iscoroutine(result):
                result = await result
            self.runtimes = {**self.runtimes, params["harness"]: result}
            reply["result"] = result
            self.heartbeat()
        elif method == "llm.complete":
            reply["result"] = {"status": "streaming"}
            self._frames.put_nowait(reply)
            done = {"request_id": params["request_id"], **self.inference_result}
            self._frames.put_nowait({"jsonrpc": "2.0", "method": "llm.done", "params": done})
            return
        else:
            reply["error"] = {"code": -32601, "message": f"Unknown method: {method}"}
        self._frames.put_nowait(reply)

    def _configure(self, params: dict[str, Any]) -> dict[str, Any]:
        inference = params["local_inference_enabled"]
        self.tools = list(params["enabled_tools"])
        return {
            "applied_version": params["config_version"],
            "runtime_state": "active",
            "observed_tools": [{"name": name} for name in self.tools],
            "capabilities": {
                "tools": self.tools,
                "inference": inference,
                "local_inference": inference,
                "local_model_runtime": params["ollama_runtime"] if inference else None,
            },
            "runtime_metadata": {
                "local_inference_enabled": inference,
                "ollama_runtime": params["ollama_runtime"],
                **({"harness_runtimes": self.runtimes} if self.harness else {}),
            },
        }


class Controller:
    """One controller replica."""

    def __init__(self, session_factory: Any, name: str) -> None:
        self.name = name
        self.session_factory = session_factory
        self.websocket = WebSocketExecutorProvider()
        self.sockets: list[asyncio.Task[None]] = []
        self.providers = SimpleNamespace(
            _session_factory=session_factory,
            auth=SimpleNamespace(
                verify_executor_token=lambda token: {"sub": token, "etv": 0},
                sign_executor_token=None,
            ),
            executor=SimpleNamespace(websocket=self.websocket),
            credentials=None,
            memory=MemoryBackends({}),
            secrets=SimpleNamespace(get_secret=self._no_secret),
        )
        self.state = SimpleNamespace(
            session_factory=session_factory,
            providers=self.providers,
            executor_connection_ownership=ExecutorConnectionOwnership(session_factory, name),
        )
        self.preparation = HarnessPreparation(
            session_factory, InferenceRouter(self.websocket, session_factory=session_factory)
        )
        self.state.harness_preparation = self.preparation
        self.app = SimpleNamespace(state=self.state)
        # Visible executors of the other controllers, without the poll of production.
        self.websocket._cluster_enabled = True
        self.websocket._cluster_session_factory = session_factory
        self.websocket._cluster_directory = SimpleNamespace(get_ready_many=self._peers)
        self.websocket._cluster_runtime = SimpleNamespace(owner_id=name)
        self.websocket._cluster_auth = SimpleNamespace()

    @staticmethod
    async def _no_secret(*_: Any, **__: Any) -> None:
        return None

    @staticmethod
    async def _peers(owner_ids: Any) -> dict[str, Any]:
        return {
            owner: SimpleNamespace(internal_url="http://peer.example.org") for owner in owner_ids
        }

    async def connect(self, executor: ScriptedExecutor) -> ScriptedExecutor:
        """Connect an executor and wait until the endpoint has configured it."""

        executor.app = self.app  # type: ignore[attr-defined]
        self.sockets.append(
            asyncio.create_task(
                handle_executor_websocket(
                    executor,  # type: ignore[arg-type]
                    self.websocket,
                    self.providers,
                    self.session_factory,
                )
            )
        )
        await until(lambda: self.websocket.get_ready_connection(executor.executor_id) is not None)
        return executor

    async def close(self) -> None:
        await self.preparation.stop()
        for task in self.sockets:
            task.cancel()
        for task in self.sockets:
            with contextlib.suppress(asyncio.CancelledError):
                await task


async def until(condition: Callable[[], Any], timeout: float = 5.0) -> None:
    async with asyncio.timeout(timeout):
        while True:
            result = condition()
            if asyncio.iscoroutine(result):
                result = await result
            if result:
                return
            await asyncio.sleep(0.01)


async def add_executor(
    session_factory: Any, executor_id: str = EXECUTOR, **values: Any
) -> ExecutorRow:
    """Store an executor that may host harness sessions unless ``values`` say otherwise."""

    async with session_factory() as session:
        if await session.get(User, SYSTEM_USER_EMAIL) is None:
            session.add(User(email=SYSTEM_USER_EMAIL, name="System", password_hash="h"))
            await session.flush()
        await create_executor(
            session,
            executor_id=executor_id,
            name=executor_id,
            executor_type="websocket",
            **{
                "owner_email": SYSTEM_USER_EMAIL,
                "config": {"local_inference_enabled": True},
                "enabled_tools": [],
                "enabled_tool_groups": [],
                **values,
            },
        )
        await session.commit()
    return await executor_row(session_factory, executor_id)


async def add_provider(
    session_factory: Any, provider_id: str = "claude", *, status: str = "active", **config: Any
) -> None:
    """Store a Claude Code provider for :data:`EXECUTOR` unless ``config`` says otherwise."""

    async with session_factory() as session:
        session.add(
            LLMProvider(
                provider_id=provider_id,
                display_name=provider_id,
                location="executor",
                backend="litellm",
                owner_email=SYSTEM_USER_EMAIL,
                status=status,
                config={
                    "preset": "claude_code",
                    "credential_kind": "subscription_token",
                    "auth_config": {"mode": "secret", "secret_name": "claude-token"},
                    "executor_id": EXECUTOR,
                    **config,
                },
            )
        )
        await session.commit()


async def executor_row(session_factory: Any, executor_id: str = EXECUTOR) -> ExecutorRow:
    async with session_factory() as session:
        row = await get_executor_row(session, executor_id)
        assert row is not None
        return row


def inference_metadata(config: dict[str, Any]) -> dict[str, Any]:
    """What an executor with this configuration reports when it applied it."""

    desired = resolve_executor_local_inference_config(config)
    runtime = desired.ollama_runtime.model_dump(mode="json") | {
        "endpoint": desired.ollama_runtime.endpoint,
        "management_enabled": desired.ollama_management_enabled,
    }
    return {"local_inference_enabled": True, "ollama_runtime": runtime}
