"""Controllers and executors for harness tests, on one database.

Real: the executor endpoint of the controller, the executor runner with its harness host,
``LLMService`` with route recovery, the harness service and its store. Only the sockets
are replaced: the one between controller and executor, and the bridge between controllers.
"""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import sqlalchemy as sa
from starlette.websockets import WebSocketDisconnect

from cognis.artifacts.store import ArtifactStore, ArtifactStoreConfig
from cognis.core.harness_executors import harness_host_refusal
from cognis.core.redis_service import RedisService
from cognis.executor.harness.host import HarnessHost
from cognis.executor.runner import ExecutorConfig, ExecutorRunner
from cognis.ownership import SYSTEM_USER_EMAIL
from cognis.providers.credentials.encrypted_db import EncryptedDBCredentialsProvider
from cognis.providers.executor.websocket import WebSocketExecutorProvider
from cognis.providers.llm.harness_contracts import (
    HARNESS_PROTOCOL,
    HARNESS_RUNTIMES_KEY,
    HarnessKind,
)
from cognis.providers.llm.inference_router import InferenceRouter
from cognis.providers.llm.recovery_policy import NamedRouteConfig
from cognis.providers.llm.route_store import InferenceRouteStore
from cognis.providers.llm.service import LLMService
from cognis.store import queries
from cognis.store.models import HarnessSessionRow
from tests.unit.harness_env import Controller, add_executor, executor_row

SESSION = "session-hooks"
MODEL = "claude-opus-5-5"


class _RunnerSocket:
    """The executor's end of the socket."""

    def __init__(self) -> None:
        self.incoming: asyncio.Queue[str | None] = asyncio.Queue()
        self.outgoing: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()

    async def send(self, raw: str) -> None:
        self.outgoing.put_nowait(json.loads(raw))

    def __aiter__(self) -> _RunnerSocket:
        return self

    async def __anext__(self) -> str:
        raw = await self.incoming.get()
        if raw is None:
            raise StopAsyncIteration
        return raw

    async def close(self, *_: Any, **__: Any) -> None:
        self.disconnect()

    def disconnect(self) -> None:
        self.incoming.put_nowait(None)
        self.outgoing.put_nowait(None)


class Executor:
    """One executor process. It is also the controller's end of its socket."""

    def __init__(self, executor_id: str, *, prompt_cache_ttl: bool = True) -> None:
        self.executor_id = executor_id
        # False imitates an executor from before ``HarnessConfig.prompt_cache_ttl``.
        self.prompt_cache_ttl = prompt_cache_ttl
        self.runner = ExecutorRunner(
            ExecutorConfig(executor_id=executor_id, controller_token=executor_id)
        )
        self.socket = _RunnerSocket()
        # Every request the controller sent, as (method, parameters).
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self._loops: asyncio.Task[None] | None = None

    @property
    def host(self) -> HarnessHost:
        """Return the harness host of the runner."""
        assert self.runner._harness_host is not None
        return self.runner._harness_host

    def exchanges(self) -> list[dict[str, Any]]:
        """Return the exchange requests this executor got."""
        return [
            params["request_kwargs"]["harness"]
            for method, params in self.calls
            if method == "llm.complete"
        ]

    def uploads(self) -> int:
        """Return how many complete transcripts this executor got."""
        return sum(
            method == "harness.transcript_part" and params["last"] for method, params in self.calls
        )

    async def stop(self) -> None:
        """End the process; the controller notices the closed socket."""
        self.socket.disconnect()
        if self._loops is not None:
            await asyncio.wait({self._loops}, timeout=10)
        if self.runner._harness_host is not None:
            await self.runner._harness_host.close()

    # What the controller's endpoint uses of a Starlette socket.
    async def accept(self) -> None:
        self._loops = asyncio.create_task(self.runner._run_connection_loops(self.socket))
        params = {
            "token": self.executor_id,
            "platform": {"os": "linux"},
            "harness_protocol": HARNESS_PROTOCOL,
            HARNESS_RUNTIMES_KEY: {},
            **({"harness_prompt_cache_ttl": True} if self.prompt_cache_ttl else {}),
        }
        self.socket.outgoing.put_nowait(
            {"jsonrpc": "2.0", "id": "ready", "method": "executor.ready", "params": params}
        )

    async def receive_json(self) -> dict[str, Any]:
        frame = await self.socket.outgoing.get()
        if frame is None:
            raise WebSocketDisconnect(code=1000)
        return frame

    async def send_json(self, frame: dict[str, Any]) -> None:
        if frame.get("id") == "ready":
            return
        if "method" in frame:
            self.calls.append((frame["method"], frame.get("params") or {}))
        self.socket.incoming.put_nowait(json.dumps(frame))

    async def send_text(self, text: str) -> None:
        await self.send_json(json.loads(text))

    async def close(self, *_: Any, **__: Any) -> None:
        self.socket.disconnect()


class Stack:
    """Everything behind one database."""

    def __init__(
        self, factory: Any, directory: Path, usage_capture: Any, redis_url: str = ""
    ) -> None:
        self.factory = factory
        # Replicas share Redis only when a test names one.
        self.redis_url = redis_url
        self.redis: list[RedisService] = []
        self.directory = directory
        self.usage_capture = usage_capture
        self.monkeypatch = pytest.MonkeyPatch()
        self.controllers: list[Controller] = []
        self.executors: list[Executor] = []
        self.secrets: dict[str, str] = {}
        self.artifacts = ArtifactStore(
            ArtifactStoreConfig(path=str(directory / "objects"), signing_secret="harness")
        )
        self.key_path = directory / "credentials.key"
        self.key_path.write_bytes(base64.urlsafe_b64encode(b"k" * 32))

    async def get_secret(self, name: str, *_: Any, **__: Any) -> str:
        """Act as the secrets provider of every controller."""
        return self.secrets[name]

    async def set_secret(self, name: str, value: str, *_: Any, **__: Any) -> None:
        """Store what a controller refreshed."""
        self.secrets[name] = value

    def controller(self, name: str = "controller-a") -> Controller:
        """Start a replica with empty memory."""
        controller = Controller(self.factory, name)
        self.redis.append(redis := RedisService(self.redis_url))
        controller.websocket.get_executor = self._bridge(controller.websocket)  # type: ignore[method-assign]
        controller.llm = LLMService(  # type: ignore[attr-defined]
            self.factory,
            self,
            InferenceRouter(controller.websocket, session_factory=self.factory),
            EncryptedDBCredentialsProvider(self.factory, str(self.key_path)),
            self.artifacts,
            usage_capture=self.usage_capture,
            redis_service=redis,
        )
        self.controllers.append(controller)
        return controller

    def _bridge(self, websocket: WebSocketExecutorProvider) -> Any:
        original = websocket.get_executor

        async def get_executor(handle: Any) -> Any:
            for controller in self.controllers:
                connection = controller.websocket._connections.get(handle.executor_id)
                if connection is not None and connection.connected:
                    return connection
            return await original(handle)

        return get_executor

    async def executor(
        self,
        controller: Controller,
        installed: Path,
        executor_id: str = "exec-1",
        *,
        harness: HarnessKind = HarnessKind.CLAUDE_CODE,
        prompt_cache_ttl: bool = True,
        **row: Any,
    ) -> Executor:
        """Start an executor with one harness and connect it to one controller."""
        self.monkeypatch.setenv("XDG_DATA_HOME", str(self.directory / executor_id))
        config = {
            "local_inference_enabled": True,
            "harness_runtime": {
                "codex_path" if harness is HarnessKind.CODEX else "claude_code_path": str(installed)
            },
        }
        if row.pop("add", True):
            await add_executor(self.factory, executor_id, config=config, **row)
        executor = Executor(executor_id, prompt_cache_ttl=prompt_cache_ttl)
        self.executors.append(executor)
        await controller.connect(executor)  # type: ignore[arg-type]
        async with asyncio.timeout(30):
            while True:
                stored = await executor_row(self.factory, executor_id)
                if not harness_host_refusal(
                    stored, provider_owner=stored.owner_email, harness=harness
                ):
                    break
                await asyncio.sleep(0.02)
        executor.calls.clear()
        return executor

    async def provider(
        self,
        provider_id: str = "claude",
        *,
        secret: str = "synthetic-key-000001",
        model: str = MODEL,
        model_info: dict[str, Any] | None = None,
        owner: str = SYSTEM_USER_EMAIL,
        **config: Any,
    ) -> None:
        """Store a provider with its credential, for Claude Code unless ``config`` differs."""
        self.secrets[provider_id] = secret
        async with self.factory() as db:
            await queries.create_llm_provider(
                db,
                provider_id=provider_id,
                display_name=provider_id,
                location="executor",
                backend="litellm",
                owner_email=owner,
                config={
                    "preset": "claude_code",
                    "credential_kind": "api_key",
                    "auth_config": {"mode": "secret", "secret_name": provider_id},
                    "executor_labels": {},
                    "models": [{"model_id": model, **(model_info or {})}],
                    **config,
                },
            )
            await db.commit()

    async def route(self, *targets: tuple[str, str], name: str = "mixed", **recovery: Any) -> str:
        """Store a named route over (provider, model) targets; returns its model name."""
        await InferenceRouteStore(self.factory).save(
            NamedRouteConfig(
                name=name,
                targets=[
                    {"provider_id": provider_id, "model": model, "priority": index}
                    for index, (provider_id, model) in enumerate(targets)
                ],
                recovery={"max_retries_per_target": 0, **recovery},
            ),
            owner=SYSTEM_USER_EMAIL,
        )
        return f"cognis/{name}"

    async def row(self, session_id: str = SESSION) -> HarnessSessionRow | None:
        """Return the stored harness session of a Cognis session."""
        async with self.factory() as db:
            row: HarnessSessionRow | None = await db.scalar(
                sa.select(HarnessSessionRow).where(HarnessSessionRow.session_id == session_id)
            )
            return row

    async def close(self) -> None:
        """Stop every process of the stack."""
        for executor in self.executors:
            await executor.stop()
        for controller in self.controllers:
            await controller.close()
        for redis in self.redis:
            await redis.aclose()
        self.monkeypatch.undo()


async def collect(stream: AsyncIterator[dict[str, Any]]) -> Answer:
    """Read a complete answer."""
    return Answer([chunk async for chunk in stream])


class Answer:
    """What the caller of ``stream_generate`` got."""

    def __init__(self, chunks: list[dict[str, Any]]) -> None:
        self.chunks = chunks
        self.text = "".join(
            choice.get("delta", {}).get("content") or ""
            for chunk in chunks
            for choice in chunk.get("choices") or ()
        )

    @property
    def response_id(self) -> str | None:
        """Return the anchor the final chunk reports."""
        harness = self.chunks[-1].get("harness")
        return harness["response_id"] if harness else None
