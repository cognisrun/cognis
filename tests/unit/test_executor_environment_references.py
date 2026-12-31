"""A controller marks environment references only for executors that announced they resolve them."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import litellm
import pytest
from litellm.secret_managers.main import get_secret as litellm_own_get_secret

from cognis.executor import inference as executor_inference
from cognis.executor.inference import InferenceHandler
from cognis.executor.runner import ExecutorRunner
from cognis.models.tool import ExecutorCapabilities, ExecutorConfig
from cognis.ownership import SYSTEM_USER_EMAIL
from cognis.providers.executor.websocket import WebSocketExecutorConnection
from cognis.providers.llm.inference_router import InferenceRouter
from cognis.providers.llm.litellm import LiteLLMProvider
from cognis.providers.llm.litellm_environment import (
    ENVIRONMENT_REFERENCES_KEY,
    ENVIRONMENT_REFERENCES_PROTOCOL,
)
from cognis.store.models import LLMProvider

pytestmark = pytest.mark.asyncio

MODEL = "litellm_proxy/synthetic-model"


class Proxy:
    """A loopback LiteLLM proxy that records every request body."""

    def __init__(self) -> None:
        self.bodies: list[str] = []
        proxy = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("content-length", 0))
                proxy.bodies.append(self.rfile.read(length).decode())
                payload = json.dumps(
                    {
                        "id": "chatcmpl-1",
                        "object": "chat.completion",
                        "created": 0,
                        "model": "synthetic-model",
                        "choices": [
                            {
                                "index": 0,
                                "message": {"role": "assistant", "content": "ok"},
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                    }
                ).encode()
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self) -> None:  # noqa: N802
                proxy.reads.append(self.path)
                bearer = self.headers.get("authorization") == "Bearer synthetic-proxy-key"
                if self.path == "/v1/models" and bearer:
                    body: dict[str, Any] = {"data": [{"id": "synthetic-model"}]}
                elif self.path == "/v1/voices" and (
                    self.headers.get("xi-api-key") == "synthetic-proxy-key"
                ):
                    body = {"voices": [{"voice_id": "synthetic-voice", "name": "Synthetic"}]}
                else:
                    self.send_response(401)
                    self.send_header("content-length", "0")
                    self.end_headers()
                    return
                payload = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args: Any) -> None:
                pass

        self.reads: list[str] = []
        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()


@pytest.fixture
def proxy(monkeypatch: pytest.MonkeyPatch) -> Iterator[Proxy]:
    server = Proxy()
    monkeypatch.setenv("SYNTHETIC_PROXY_URL", server.url)
    monkeypatch.setenv("SYNTHETIC_PROXY_KEY", "synthetic-proxy-key")
    monkeypatch.setenv("SYNTHETIC_API_VERSION", "2024-01-01")
    yield server
    server.server.shutdown()
    server.server.server_close()


class Executor:
    """An executor connection that hands each request to a real executor runner."""

    def __init__(self, *, current: bool) -> None:
        self.executor_id = "synthetic-executor"
        self.runner = ExecutorRunner(ExecutorConfig(executor_id=self.executor_id))
        self.runner._inference_handler = InferenceHandler()
        self.runner._send_rpc_result = AsyncMock()  # type: ignore[method-assign]
        self.runner._send_rpc_error = AsyncMock()  # type: ignore[method-assign]
        report = SimpleNamespace(model_dump=lambda **_: {})
        ready = self.runner._build_ready_params(None, report)  # type: ignore[arg-type]
        if not current:
            # An executor from before the protocol announced nothing.
            del ready["environment_reference_protocol"]
        # The same executor.ready negotiation as cognis.api.executor_ws.
        self.capabilities = ExecutorCapabilities(
            inference=True,
            environment_references=(
                ready.get("environment_reference_protocol") == ENVIRONMENT_REFERENCES_PROTOCOL
            ),
        )
        self.received: list[dict[str, Any]] = []

    # The controller side of model discovery, as a real connection sends it.
    llm_discover_models = WebSocketExecutorConnection.llm_discover_models

    async def rpc_call(self, method: str, params: dict[str, Any], **_: Any) -> dict[str, Any]:
        if method == "llm.complete":
            self.received.append(dict(params["request_kwargs"]))
            await self.runner._handle_llm_complete(None, "1", params)
        elif method == "llm.discover_models":
            self.received.append(dict(params))
            await self.runner._handle_llm_discover_models(None, "1", params)
        else:
            assert method == "llm.discover_voices"
            self.received.append(dict(params))
            await self.runner._handle_llm_discover_voices(None, "1", params)
        if self.runner._send_rpc_error.await_count:
            raise RuntimeError(str(self.runner._send_rpc_error.call_args.args[3]))
        return dict(self.runner._send_rpc_result.call_args.args[2])


def shared_provider(executor: Executor, **config: Any) -> LLMProvider:
    return LLMProvider(
        provider_id="shared-proxy",
        display_name="Shared proxy",
        location="executor",
        backend="litellm",
        owner_email=SYSTEM_USER_EMAIL,
        config={
            "preset": "openai_compatible",
            "executor_id": executor.executor_id,
            "auth_config": {"mode": "env", "env_var": "SYNTHETIC_PROXY_KEY"},
            **config,
        },
        status="active",
    )


def controller_for(executor: Executor, provider: LLMProvider) -> LiteLLMProvider:
    """The controller's provider manager, with ``provider`` stored and ``executor`` connected."""

    class Session:
        async def __aenter__(self) -> Session:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        async def get(self, model: object, provider_id: str) -> LLMProvider | None:
            return provider if provider_id == provider.provider_id else None

    router = InferenceRouter(SimpleNamespace())
    router._find_executor = AsyncMock(return_value=executor)  # type: ignore[method-assign]
    return LiteLLMProvider(Session, inference_router=router)  # type: ignore[arg-type]


@pytest.mark.parametrize("current", [True, False])
async def test_discovery_on_an_executor_resolves_references_like_a_request(
    proxy: Proxy, monkeypatch: pytest.MonkeyPatch, current: bool
) -> None:
    executor = Executor(current=current)
    models = shared_provider(executor, preset="groq", base_url="os.environ/SYNTHETIC_PROXY_URL")
    voices = shared_provider(
        executor, preset="elevenlabs", base_url="os.environ/SYNTHETIC_PROXY_URL"
    )

    if not current:
        # An older executor gets no marker and resolves nothing: discovery fails there, as
        # before, instead of sending it an option it does not know.
        with pytest.raises(Exception):  # noqa: B017
            await controller_for(executor, models).discover_models("shared-proxy")
        assert ENVIRONMENT_REFERENCES_KEY not in executor.received[0]
        assert proxy.reads == []
        return

    found = await controller_for(executor, models).discover_models("shared-proxy")
    listed = await controller_for(executor, voices).discover_voices("shared-proxy")

    assert [entry["model_id"] for entry in found] == ["synthetic-model"]
    assert listed == [{"voice_id": "synthetic-voice", "name": "Synthetic"}]
    assert proxy.reads == ["/v1/models", "/v1/voices"]
    for sent in executor.received:
        assert sent[ENVIRONMENT_REFERENCES_KEY] == ["base_url"]
        assert sent["base_url"] == "os.environ/SYNTHETIC_PROXY_URL"


async def generate(executor: Executor, **config: Any) -> dict[str, Any]:
    """Run one request of a shared provider on ``executor``, as the controller sends it."""

    provider = LLMProvider(
        provider_id="shared-proxy",
        display_name="Shared proxy",
        location="executor",
        backend="litellm",
        owner_email=SYSTEM_USER_EMAIL,
        config={
            "preset": "litellm_proxy",
            "executor_id": executor.executor_id,
            "auth_config": {"mode": "env", "env_var": "SYNTHETIC_PROXY_KEY"},
            **config,
        },
        status="active",
    )
    request_kwargs = await LiteLLMProvider(None)._resolve_provider_kwargs(provider)
    assert ENVIRONMENT_REFERENCES_KEY in request_kwargs
    router = InferenceRouter(SimpleNamespace())
    router._find_executor = AsyncMock(return_value=executor)  # type: ignore[method-assign]
    return await router.route_generate(
        messages=[{"role": "user", "content": "hello"}],
        model=MODEL,
        executor_id=executor.executor_id,
        request_kwargs={**request_kwargs, "cognis_nonstreaming": True},
    )


async def test_current_executor_resolves_the_references_from_its_environment(
    proxy: Proxy,
) -> None:
    executor = Executor(current=True)

    response = await generate(executor, base_url="os.environ/SYNTHETIC_PROXY_URL")

    assert "ok" in json.dumps(response)
    assert executor.received[0][ENVIRONMENT_REFERENCES_KEY] == ["api_base", "base_url"]
    assert proxy.bodies
    assert not [body for body in proxy.bodies if "cognis_" in body]


async def test_older_executor_gets_no_option_it_does_not_know(
    proxy: Proxy, monkeypatch: pytest.MonkeyPatch
) -> None:
    # An executor from before the protocol: LiteLLM's own reference lookup, and request
    # options go to LiteLLM as they come; LiteLLM forwards unknown ones to the proxy.
    monkeypatch.setattr(litellm, "get_secret", litellm_own_get_secret)
    monkeypatch.setattr(executor_inference, "host_request_kwargs", dict)
    executor = Executor(current=False)

    response = await generate(
        executor, base_url=proxy.url, api_version="os.environ/SYNTHETIC_API_VERSION"
    )

    assert "ok" in json.dumps(response)
    assert ENVIRONMENT_REFERENCES_KEY not in executor.received[0]
    # As before the protocol: the reference itself, for the executor's LiteLLM.
    assert executor.received[0]["api_version"] == "os.environ/SYNTHETIC_API_VERSION"
    assert proxy.bodies
    assert not [body for body in proxy.bodies if "cognis_" in body]
