from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from cognis.api.executor_runtime import negotiate_ready_capabilities
from cognis.core.agent_loop import (
    _MAX_FAILED_TOOL_ARGUMENT_PREVIEW_CHARS,
    _MAX_TOOL_CALL_ARGUMENT_CHARS,
    StreamAccumulator,
)
from cognis.executor.backends.litellm import LiteLLMExecutorBackend
from cognis.executor.inference_types import CognisInferenceRequest
from cognis.executor.runner import ExecutorRunner
from cognis.models.config import GeneratedImage, ImageGenerationResult
from cognis.models.tool import ExecutorCapabilities, ExecutorConfig
from cognis.providers.llm.errors import LLMStreamProviderError, ToolArgumentParseFailure
from cognis.providers.llm.inference_router import InferenceRouter
from cognis.store.database import create_engine, create_session_factory
from cognis.store.models import (
    Base,
    LLMProvider,
    LocalModelDeployment,
    LocalModelTargetStatus,
    User,
)
from cognis.store.queries import create_executor


def _handle(executor_id: str, metadata: dict[str, object]) -> SimpleNamespace:
    return SimpleNamespace(
        executor_id=executor_id,
        metadata=metadata,
        capabilities=SimpleNamespace(local_inference=True),
    )


class _Connection:
    def __init__(self) -> None:
        self.discover_calls: list[dict[str, object]] = []

    async def llm_complete_stream(self, **_: object):
        yield {"content": "Hello", "tool_calls": None, "reasoning_content": None, "index": 0}
        yield {
            "content": None,
            "tool_calls": None,
            "reasoning_content": '{"decision":"revise"}',
            "reasoning": "Need tests",
            "refusal": None,
            "index": 1,
        }
        yield {
            "content": None,
            "tool_calls": [
                {
                    "id": "call_1",
                    "function": {"name": "search_tools", "arguments": '{"query":"docs"}'},
                }
            ],
            "reasoning_content": None,
            "index": 1,
        }
        yield {"done": True, "usage": {"total_tokens": 9}, "finish_reason": "stop"}

    async def rpc_call(self, method: str, params: dict[str, object], timeout: float | None = None):
        del timeout
        if method == "llm.image_generate":
            return ImageGenerationResult(
                images=[GeneratedImage(b64_json="abc", content_type="image/png")],
                model="img",
            )
        if method == "llm.transcribe":
            assert params["model"] == "whisper-1"
            return {"text": "hello from audio", "model": "whisper-1"}
        raise AssertionError(f"unexpected method {method}")

    async def llm_discover_models(self, **kwargs: object):
        self.discover_calls.append(kwargs)
        return [{"model_id": "ollama/llama3.2", "name": "llama3.2"}]


class _Provider:
    def __init__(self) -> None:
        self.connection = _Connection()

    async def list_active(self):
        return [_handle("exec-1", {"labels": {"location": "local"}})]

    async def get_executor(self, handle: SimpleNamespace):
        assert handle.executor_id == "exec-1"
        return self.connection


class _TimedOutConnection(_Connection):
    """The transport gave up waiting; the executor may still be answering."""

    def __init__(self, ended: bool) -> None:
        super().__init__()
        self.ended = ended
        self.requests: list[str] = []
        self.cancelled: list[str] = []

    async def llm_complete_stream(self, *, request_id: str, **_: object):
        self.requests.append(request_id)
        yield {"content": "Hel"}
        yield {
            "error": "LLM inference timed out",
            "mid_stream_failure": True,
            **({"done": True} if self.ended else {}),
        }

    async def cancel_inference(self, request_id: str) -> None:
        self.cancelled.append(request_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("ended", [False, True], ids=["timed-out-here", "ended-there"])
async def test_a_failure_made_on_the_way_cancels_the_request_on_the_executor(
    ended: bool,
) -> None:
    provider = _Provider()
    connection = provider.connection = _TimedOutConnection(ended)
    router = InferenceRouter(provider)

    chunks = [chunk async for chunk in router.route_stream(messages=[], model="gpt-5.4")]

    assert chunks[-1]["error"] == "LLM inference timed out"
    assert connection.cancelled == ([] if ended else connection.requests)


@pytest.mark.asyncio
async def test_incomplete_response_survives_executor_backend_and_controller_decode(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _provider_events():
        yield {
            "type": "response.output_item.added",
            "item": {"type": "message", "id": "msg_1", "content": []},
        }
        yield {
            "type": "response.output_text.delta",
            "item_id": "msg_1",
            "delta": "partial",
        }
        yield {
            "type": "response.incomplete",
            "response": {
                "id": "resp_123",
                "status": "incomplete",
                "output": [
                    {
                        "type": "message",
                        "id": "msg_1",
                        "content": [{"type": "output_text", "text": "partial"}],
                    }
                ],
                "usage": {"input_tokens": 100, "output_tokens": 50},
                "incomplete_details": {"reason": "max_output_tokens"},
            },
        }

    async def _aresponses(**_kwargs: object):
        return _provider_events()

    monkeypatch.setattr("cognis.executor.backends.litellm.litellm.aresponses", _aresponses)
    backend = LiteLLMExecutorBackend()
    backend_chunks = [
        chunk
        async for chunk in backend.stream_complete(
            CognisInferenceRequest(
                model="openai/gpt-5.4",
                messages=[{"role": "user", "content": "continue"}],
                request_kwargs={"cognis_llm_api": "responses"},
            )
        )
    ]

    class _IncompleteConnection(_Connection):
        async def llm_complete_stream(self, **_: object):
            for chunk in backend_chunks:
                yield json.loads(json.dumps(chunk))

    provider = _Provider()
    provider.connection = _IncompleteConnection()
    result = await InferenceRouter(provider).route_generate(
        messages=[{"role": "user", "content": "continue"}],
        model="openai/gpt-5.4",
        executor_labels={"location": "local"},
        request_kwargs={"cognis_llm_api": "responses"},
    )

    assert result["choices"][0]["message"]["content"] == "partial"
    assert result["response_status"] == "incomplete"
    assert result["response_incomplete_details"] == {"reason": "max_output_tokens"}
    assert result["usage"] == {
        "input_tokens": 100,
        "output_tokens": 50,
        "prompt_tokens": 100,
        "completion_tokens": 50,
        "total_tokens": 150,
    }


@pytest.mark.asyncio
async def test_route_image_generate_accepts_executor_normalized_payload() -> None:
    provider = _Provider()

    async def rpc_call(method: str, params: dict[str, object], timeout: float | None = None):
        del timeout
        assert method == "llm.image_generate"
        assert params["images"] == [
            {"b64_json": "first", "content_type": "image/jpeg"},
            {"b64_json": "second", "content_type": "image/png"},
        ]
        return {
            "images": [{"b64_json": "result", "content_type": "image/webp"}],
            "model": "gpt-image-2",
        }

    provider.connection.rpc_call = rpc_call
    router = InferenceRouter(provider)

    result = await router.route_image_generate(
        prompt="Combine the images.",
        model="gpt-image-2",
        executor_id="exec-1",
        images=[
            {"b64_json": "first", "content_type": "image/jpeg"},
            {"b64_json": "second", "content_type": "image/png"},
        ],
    )

    assert result.model == "gpt-image-2"
    assert result.images[0].content_type == "image/webp"


class _PerformanceConnection:
    async def llm_complete_stream(self, **_: object):
        yield {"content": "Hello", "tool_calls": None, "reasoning_content": None, "index": 0}
        yield {
            "done": True,
            "usage": {"total_tokens": 9},
            "finish_reason": "stop",
            "backend_metadata": {
                "performance": {
                    "is_local": True,
                    "model": "qwen3:8b",
                    "runtime": "Ollama",
                    "executor_id": None,
                    "executor_name": None,
                    "measured_at": "2026-07-13T12:00:00Z",
                }
            },
        }


class _PerformanceProvider:
    def __init__(self) -> None:
        self.connection = _PerformanceConnection()

    async def list_active(self):
        return [
            _handle(
                "exec-1",
                {"labels": {"location": "local"}, "display_name": "Workstation"},
            )
        ]

    async def get_executor(self, handle: SimpleNamespace):
        assert handle.executor_id == "exec-1"
        return self.connection


class _MultiProvider:
    def __init__(self) -> None:
        self.connection = _Connection()
        self.selected_executor_id: str | None = None

    async def list_active(self):
        return [
            _handle("empty-labels", {"labels": {}}),
            _handle("labeled", {"labels": {"location": "local"}}),
        ]

    async def get_executor(self, handle: SimpleNamespace):
        self.selected_executor_id = str(handle.executor_id)
        return self.connection


@pytest.mark.asyncio
async def test_inference_router_route_generate_reconstructs_normalized_response() -> None:
    router = InferenceRouter(_Provider())

    result = await router.route_generate(
        messages=[{"role": "user", "content": "hi"}],
        model="gpt-5.4",
        executor_labels={"location": "local"},
        request_kwargs={"cognis_llm_api": "responses"},
    )

    assert result["choices"][0]["message"]["content"] == "Hello"
    assert result["choices"][0]["message"]["reasoning_content"] == '{"decision":"revise"}'
    assert result["choices"][0]["message"]["reasoning"] == "Need tests"
    assert result["choices"][0]["message"]["tool_calls"][0]["id"] == "call_1"
    assert result["usage"]["total_tokens"] == 9


@pytest.mark.asyncio
async def test_inference_router_adds_selected_executor_to_performance_snapshot() -> None:
    router = InferenceRouter(_PerformanceProvider())

    chunks = [
        chunk
        async for chunk in router.route_stream(
            messages=[{"role": "user", "content": "hi"}],
            model="ollama/qwen3:8b",
            executor_labels={"location": "local"},
        )
    ]

    performance = chunks[-1]["performance"]
    assert performance["executor_id"] == "exec-1"
    assert performance["executor_name"] == "Workstation"


@pytest.mark.asyncio
async def test_inference_router_discover_models_routes_to_selected_executor() -> None:
    provider = _Provider()
    router = InferenceRouter(provider)

    result = await router.discover_models(
        preset="ollama",
        base_url="http://localhost:11434",
        api_key="",
        executor_labels={"location": "local"},
        provider_id="ollama",
        owner_email="owner@example.com",
    )

    assert result == [{"model_id": "ollama/llama3.2", "name": "llama3.2"}]
    assert provider.connection.discover_calls == [
        {
            "preset": "ollama",
            "base_url": "http://localhost:11434",
            "api_key": "",
            "provider_id": "ollama",
            "owner_email": "owner@example.com",
        }
    ]


@pytest.mark.asyncio
async def test_inference_router_discover_models_reports_unmatched_executor_id() -> None:
    router = InferenceRouter(_Provider())

    with pytest.raises(RuntimeError, match="executor_id 'missing'"):
        await router.discover_models(
            preset="ollama",
            base_url="http://localhost:11434",
            executor_id="missing",
        )


@pytest.mark.asyncio
async def test_inference_router_discover_models_rejects_missing_selector() -> None:
    router = InferenceRouter(_Provider())

    with pytest.raises(RuntimeError, match="No executor selector"):
        await router.discover_models(
            preset="ollama",
            base_url="http://localhost:11434",
        )


@pytest.mark.asyncio
async def test_inference_router_discover_models_reports_unmatched_executor_labels() -> None:
    router = InferenceRouter(_Provider())

    with pytest.raises(RuntimeError, match="executor_labels"):
        await router.discover_models(
            preset="ollama",
            base_url="http://localhost:11434",
            executor_labels={"location": "other"},
        )


@pytest.mark.asyncio
async def test_inference_router_route_generate_can_target_explicit_executor_without_labels() -> (
    None
):
    provider = _MultiProvider()
    router = InferenceRouter(provider)

    result = await router.route_generate(
        messages=[{"role": "user", "content": "hi"}],
        model="gpt-5.4",
        executor_id="empty-labels",
        request_kwargs={"cognis_llm_api": "responses"},
    )

    assert result["choices"][0]["message"]["content"] == "Hello"
    assert provider.selected_executor_id == "empty-labels"


class _PoolConnection:
    def __init__(self, executor_id: str) -> None:
        self.executor_id = executor_id
        self.requests: list[dict[str, Any]] = []

    async def llm_complete_stream(self, **request: Any):
        self.requests.append(request)
        yield {"content": f"served by {self.executor_id}"}
        yield {"done": True, "finish_reason": "stop"}

    async def rpc_call(self, method: str, params: dict[str, Any], timeout: float | None = None):
        del method, timeout
        self.requests.append(params)
        return {"choices": [{"message": {"content": f"served by {self.executor_id}"}}]}

    async def cancel_inference(self, request_id: str) -> None:
        del request_id


class _Pool:
    """Connected executors, listed in selection order."""

    def __init__(self, *handles: SimpleNamespace) -> None:
        self.handles = list(handles)
        self.connections = {
            handle.executor_id: _PoolConnection(handle.executor_id) for handle in handles
        }

    async def list_active(self):
        return self.handles

    async def get_executor(self, handle: SimpleNamespace):
        return self.connections[handle.executor_id]


def _pool() -> _Pool:
    local = {"location": "local"}
    no_inference = _handle("no-inference", {"shared": True, "labels": local})
    no_inference.capabilities.local_inference = False
    return _Pool(
        _handle("tools", {"shared": True, "labels": local}),
        _handle("harness", {"shared": True, "labels": {**local, "harness": "claude"}}),
        no_inference,
        _handle("private", {"owner_email": "owner@example.com", "labels": local}),
    )


def _content(response: dict[str, Any]) -> str:
    return response["choices"][0]["message"]["content"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("selector", "preferred", "expected"),
    [
        pytest.param({"executor_id": "harness"}, "tools", "harness", id="executor-id-decides"),
        pytest.param(
            {"executor_labels": {"harness": "claude"}},
            "tools",
            "harness",
            id="preferred-fails-labels",
        ),
        pytest.param(
            {"executor_labels": {"location": "local"}},
            "harness",
            "harness",
            id="preferred-matches",
        ),
        pytest.param(
            {"executor_labels": {"location": "local"}},
            "offline",
            "tools",
            id="preferred-not-connected",
        ),
        pytest.param(
            {"executor_labels": {"location": "local"}},
            "no-inference",
            "tools",
            id="preferred-without-inference",
        ),
        pytest.param(
            {"executor_labels": {"location": "local"}},
            "private",
            "tools",
            id="preferred-not-shared",
        ),
    ],
)
async def test_inference_router_treats_executor_affinity_as_preference(
    selector: dict[str, Any], preferred: str, expected: str
) -> None:
    pool = _pool()

    response = await InferenceRouter(pool).route_generate(
        messages=[{"role": "user", "content": "hi"}],
        model="gpt-5.4",
        request_kwargs={"_cognis_executor_affinity_id": preferred},
        backend_metadata={"_cognis_executor_affinity_id": preferred},
        **selector,
    )

    assert _content(response) == f"served by {expected}"
    sent = pool.connections[expected].requests[-1]
    assert "_cognis_executor_affinity_id" not in sent["request_kwargs"]
    assert "_cognis_executor_affinity_id" not in sent["backend_metadata"]


@pytest.mark.asyncio
async def test_inference_router_affinity_does_not_replace_unavailable_executor_id() -> None:
    with pytest.raises(RuntimeError, match="No executor matches the provider selector"):
        await InferenceRouter(_pool()).route_generate(
            messages=[{"role": "user", "content": "hi"}],
            model="gpt-5.4",
            executor_id="offline",
            request_kwargs={"_cognis_executor_affinity_id": "tools"},
        )


@pytest.mark.asyncio
async def test_inference_router_nonstreaming_request_prefers_affinity() -> None:
    pool = _pool()

    response = await InferenceRouter(pool).route_generate(
        messages=[{"role": "user", "content": "hi"}],
        model="gpt-5.4",
        executor_labels={"location": "local"},
        request_kwargs={"cognis_nonstreaming": True, "_cognis_executor_affinity_id": "harness"},
    )

    assert _content(response) == "served by harness"
    assert (
        "_cognis_executor_affinity_id"
        not in pool.connections["harness"].requests[-1]["request_kwargs"]
    )


@pytest.mark.asyncio
async def test_inference_router_affinity_respects_managed_model_readiness(
    tmp_path: Path,
) -> None:
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'affinity.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = create_session_factory(engine)
    owner = "owner@example.com"
    try:
        async with session_factory() as session:
            session.add(User(email=owner, name="Owner", role="user"))
            await session.flush()
            for executor_id in ("cold", "warm", "warm-too"):
                row = await create_executor(
                    session,
                    executor_id=executor_id,
                    name=executor_id,
                    executor_type="websocket",
                    owner_email=owner,
                )
                row.runtime_state = "active"
                row.desired_config_version = 1
                row.applied_config_version = 1
                row.runtime_metadata = {
                    "local_inference_enabled": True,
                    "ollama_runtime": {
                        "runtime_type": "ollama",
                        "port": 11434,
                        "endpoint": "http://127.0.0.1:11434",
                        "management_enabled": True,
                        "max_concurrent_pulls": 1,
                        "disk_headroom_bytes": 5 * 1024**3,
                    },
                }
            session.add(
                LLMProvider(
                    provider_id="ollama-provider",
                    display_name="Ollama",
                    location="executor",
                    backend="litellm",
                    owner_email=owner,
                    config={"preset": "ollama"},
                    status="active",
                )
            )
            session.add(
                LocalModelDeployment(
                    deployment_id="lmd-affinity",
                    owner_email=owner,
                    provider_id="ollama-provider",
                    requested_ref="llama3.2",
                    canonical_name="llama3.2:latest",
                    runtime_name="llama3.2:latest",
                    source="ollama",
                    revision="latest",
                    selector={"executor_ids": ["cold", "warm", "warm-too"], "match_labels": {}},
                )
            )
            for executor_id, state in (
                ("cold", "pending"),
                ("warm", "ready"),
                ("warm-too", "ready"),
            ):
                session.add(
                    LocalModelTargetStatus(
                        target_id=f"lmt-{executor_id}",
                        deployment_id="lmd-affinity",
                        executor_id=executor_id,
                        generation=1,
                        observed_generation=1,
                        state=state,
                    )
                )
            await session.commit()

        router = InferenceRouter(
            _Pool(*(_handle(name, {}) for name in ("cold", "warm", "warm-too"))), session_factory
        )

        async def served_with_preference(preferred: str) -> str:
            return _content(
                await router.route_generate(
                    messages=[{"role": "user", "content": "hi"}],
                    model="ollama/llama3.2:latest",
                    executor_labels={},
                    provider_id="ollama-provider",
                    owner_email=owner,
                    request_kwargs={"_cognis_executor_affinity_id": preferred},
                )
            )

        assert await served_with_preference("cold") == "served by warm"
        assert await served_with_preference("warm-too") == "served by warm-too"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_inference_router_unbound_label_routing_remains_load_balanced() -> None:
    provider = _MultiProvider()
    router = InferenceRouter(provider)

    await router.route_generate(
        messages=[{"role": "user", "content": "hi"}],
        model="gpt-5.4",
        executor_labels={"location": "local"},
    )

    assert provider.selected_executor_id == "labeled"


class _StructuredConnection:
    async def llm_complete_stream(self, **_: object):
        yield {
            "content": None,
            "tool_calls": None,
            "reasoning_content": {"decision": "revise", "feedback": "add tests"},
            "reasoning": ["Need tests"],
            "refusal": None,
            "index": 0,
        }
        yield {
            "done": True,
            "usage": {"total_tokens": 3},
            "finish_reason": "stop",
            "response_status": "completed",
        }


class _StructuredProvider:
    def __init__(self) -> None:
        self.connection = _StructuredConnection()

    async def list_active(self):
        return [_handle("exec-1", {"labels": {"location": "local"}})]

    async def get_executor(self, handle: SimpleNamespace):
        assert handle.executor_id == "exec-1"
        return self.connection


class _ResponseItemMetadataConnection:
    async def llm_complete_stream(self, **_: object):
        yield {
            "content": "Hello",
            "tool_calls": None,
            "reasoning_content": None,
            "response_item_id": "msg_1",
            "content_source": "response.output_text.delta",
            "response_message_phase": "commentary",
            "index": 0,
        }
        yield {"done": True, "usage": {"total_tokens": 3}, "finish_reason": "stop"}


class _ResponseItemMetadataProvider:
    def __init__(self) -> None:
        self.connection = _ResponseItemMetadataConnection()

    async def list_active(self):
        return [_handle("exec-1", {"labels": {"location": "local"}})]

    async def get_executor(self, handle: SimpleNamespace):
        assert handle.executor_id == "exec-1"
        return self.connection


@pytest.mark.asyncio
async def test_inference_router_route_generate_serializes_structured_reasoning_fields() -> None:
    router = InferenceRouter(_StructuredProvider())

    result = await router.route_generate(
        messages=[{"role": "user", "content": "hi"}],
        model="gpt-5.4",
        executor_labels={"location": "local"},
        request_kwargs={"cognis_llm_api": "responses"},
    )

    assert '"decision": "revise"' in result["choices"][0]["message"]["reasoning_content"]
    assert result["choices"][0]["message"]["reasoning"] == '["Need tests"]'
    assert result["response_status"] == "completed"


@pytest.mark.asyncio
async def test_inference_router_forwards_response_item_metadata() -> None:
    router = InferenceRouter(_ResponseItemMetadataProvider())

    chunks = [
        chunk
        async for chunk in router.route_stream(
            messages=[{"role": "user", "content": "hi"}],
            model="gpt-5.4",
            executor_labels={"location": "local"},
        )
    ]

    assert chunks[0]["response_item_id"] == "msg_1"
    assert chunks[0]["content_source"] == "response.output_text.delta"
    assert chunks[0]["response_message_phase"] == "commentary"


class _ErrorConnection:
    async def llm_complete_stream(self, **_: object):
        # The executor's own llm.done, which ends the request there.
        yield {
            "done": True,
            "error": "provider rate limit",
            "response_error": {
                "category": "rate_limit",
                "message": "provider rate limit",
                "retry_after_seconds": 23,
            },
        }


class _ErrorProvider:
    def __init__(self) -> None:
        self.connection = _ErrorConnection()

    async def list_active(self):
        return [_handle("exec-1", {"labels": {"location": "local"}})]

    async def get_executor(self, handle: SimpleNamespace):
        assert handle.executor_id == "exec-1"
        return self.connection


@pytest.mark.asyncio
async def test_inference_router_preserves_structured_stream_errors() -> None:
    router = InferenceRouter(_ErrorProvider())

    chunks = [
        chunk
        async for chunk in router.route_stream(
            messages=[{"role": "user", "content": "hi"}],
            model="gpt-5.4",
            executor_labels={"location": "local"},
        )
    ]

    assert chunks == [
        {
            "error": "provider rate limit",
            "mid_stream_failure": True,
            "response_error": {
                "category": "rate_limit",
                "message": "provider rate limit",
                "retry_after_seconds": 23,
            },
        }
    ]


@pytest.mark.asyncio
async def test_inference_router_generate_raises_structured_provider_error() -> None:
    router = InferenceRouter(_ErrorProvider())

    with pytest.raises(LLMStreamProviderError) as exc_info:
        await router.route_generate(
            messages=[{"role": "user", "content": "hi"}],
            model="gpt-5.4",
            executor_labels={"location": "local"},
        )

    assert exc_info.value.to_payload()["category"] == "rate_limit"
    assert exc_info.value.to_payload()["retry_after_seconds"] == 23


def _ready_capabilities(*, announced: bool) -> ExecutorCapabilities:
    """What executor.ready negotiates for a current executor or one from before the protocol."""

    report = SimpleNamespace(model_dump=lambda **_: {})
    ready = ExecutorRunner(ExecutorConfig(executor_id="exec-1"))._build_ready_params(
        None,
        report,  # type: ignore[arg-type]
    )
    if not announced:
        del ready["tool_argument_stream_protocol"]
    return ExecutorCapabilities(**negotiate_ready_capabilities(ready))


class _FragmentedToolConnection:
    capabilities = ExecutorCapabilities(tool_argument_replace_marker=True)

    async def llm_complete_stream(self, **_: object):
        # A streamed tool call arrives as a name-only fragment plus N
        # argument fragments, all sharing the same index. The fragments meet
        # between two equal characters.
        yield {
            "content": None,
            "tool_calls": [{"index": 0, "id": "call_frag", "function": {"name": "write_file"}}],
            "reasoning_content": None,
            "index": 0,
        }
        yield {
            "content": None,
            "tool_calls": [{"index": 0, "function": {"arguments": '{"path": "/tmp/fo'}}],
            "reasoning_content": None,
            "index": 1,
        }
        yield {
            "content": None,
            "tool_calls": [{"index": 0, "function": {"arguments": 'o.txt"}'}}],
            "reasoning_content": None,
            "index": 2,
        }
        yield {
            "content": None,
            "tool_calls": [
                {
                    "index": 1,
                    "id": "call_second",
                    "function": {"name": "bash", "arguments": '{"command": "ls"}'},
                }
            ],
            "reasoning_content": None,
            "index": 3,
        }
        yield {"done": True, "usage": {"total_tokens": 5}, "finish_reason": "tool_calls"}


class _FragmentedToolProvider:
    def __init__(self) -> None:
        self.connection = _FragmentedToolConnection()

    async def list_active(self):
        return [_handle("exec-1", {"labels": {"location": "local"}})]

    async def get_executor(self, handle: SimpleNamespace):
        return self.connection


@pytest.mark.asyncio
async def test_inference_router_route_generate_merges_fragmented_tool_calls() -> None:
    router = InferenceRouter(_FragmentedToolProvider())

    result = await router.route_generate(
        messages=[{"role": "user", "content": "hi"}],
        model="gpt-5.4",
        executor_labels={"location": "local"},
    )

    tool_calls = result["choices"][0]["message"]["tool_calls"]
    assert len(tool_calls) == 2
    assert tool_calls[0]["id"] == "call_frag"
    assert tool_calls[0]["function"]["name"] == "write_file"
    assert tool_calls[0]["function"]["arguments"] == '{"path": "/tmp/foo.txt"}'
    assert tool_calls[1]["id"] == "call_second"
    assert tool_calls[1]["function"]["arguments"] == '{"command": "ls"}'
    assert result["choices"][0]["finish_reason"] == "tool_calls"


def _tool_piece(index: int, arguments: str, **extra: Any) -> dict[str, Any]:
    return {"tool_calls": [{"index": index, "function": {"arguments": arguments}, **extra}]}


def _tool_start(index: int, name: str) -> dict[str, Any]:
    return {"tool_calls": [{"index": index, "id": f"call_{index}", "function": {"name": name}}]}


# A current executor streams pieces exactly and marks a replacement (a Responses call whose
# final arguments differ from the streamed ones).
CURRENT_EXECUTOR_STREAM = [
    _tool_start(0, "bash"),
    _tool_piece(0, '{"command": "printf a'),
    _tool_piece(0, 'a"}'),
    _tool_start(1, "read"),
    _tool_piece(1, '{"path": "a.txt"}'),
    _tool_piece(1, '{"path": "b.txt"}', replace_arguments=True),
]
# An executor from before the protocol sends the same replacement without the marker.
OLDER_EXECUTOR_STREAM = [
    _tool_start(0, "read"),
    _tool_piece(0, '{"path": "a.txt"}'),
    _tool_piece(0, '{"path": "b.txt"}'),
]


class _StreamingExecutor:
    def __init__(self, chunks: list[dict[str, Any]], *, announced: bool) -> None:
        self.capabilities = _ready_capabilities(announced=announced)
        self._chunks = chunks

    async def llm_complete_stream(self, **_: object):
        for chunk in self._chunks:
            yield chunk
        yield {"done": True, "usage": {}, "finish_reason": "tool_calls"}

    async def list_active(self):
        return [_handle("exec-1", {"labels": {"location": "local"}})]

    async def get_executor(self, handle: SimpleNamespace):
        return self


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("announced", "chunks", "expected"),
    [
        (
            True,
            CURRENT_EXECUTOR_STREAM,
            {"bash": {"command": "printf aa"}, "read": {"path": "b.txt"}},
        ),
        (False, OLDER_EXECUTOR_STREAM, {"read": {"path": "b.txt"}}),
    ],
    ids=["current-executor", "older-executor"],
)
async def test_tool_arguments_from_each_kind_of_executor(
    announced: bool, chunks: list[dict[str, Any]], expected: dict[str, Any]
) -> None:
    executor = _StreamingExecutor(chunks, announced=announced)
    request = {
        "messages": [{"role": "user", "content": "hi"}],
        "model": "gpt-5.4",
        "executor_labels": {"location": "local"},
    }

    response = await InferenceRouter(executor).route_generate(**request)
    generated = {
        call["function"]["name"]: json.loads(call["function"]["arguments"])
        for call in response["choices"][0]["message"]["tool_calls"]
    }
    accumulator = StreamAccumulator()
    async for chunk in InferenceRouter(executor).route_stream(**request):
        accumulator.feed(chunk)
    streamed = {call.name: call.arguments for call in accumulator.get_tool_calls()}

    assert generated == expected
    assert streamed == expected


@pytest.mark.asyncio
async def test_an_oversized_call_from_an_older_executor_stays_rejected() -> None:
    text = "a" * _MAX_TOOL_CALL_ARGUMENT_CHARS
    chunks = [
        _tool_start(0, "write"),
        _tool_piece(0, '{"text": "' + text + '"}'),
        # A different whole object, which the earlier join takes as a replacement.
        _tool_piece(0, '{"text": "short"}'),
    ]
    accumulator = StreamAccumulator()
    async for chunk in InferenceRouter(_StreamingExecutor(chunks, announced=False)).route_stream(
        messages=[{"role": "user", "content": "hi"}],
        model="gpt-5.4",
        executor_labels={"location": "local"},
    ):
        accumulator.feed(chunk)

    (call,) = accumulator.get_tool_calls()
    assert isinstance(call, ToolArgumentParseFailure)
    assert call.recovery_attempts == ("tool_call_arguments_too_large",)
    assert len(call.raw) <= _MAX_FAILED_TOOL_ARGUMENT_PREVIEW_CHARS


@pytest.mark.asyncio
async def test_inference_router_route_transcribe_returns_result() -> None:
    router = InferenceRouter(_Provider())

    result = await router.route_transcribe(
        audio_bytes=b"abc",
        mime_type="audio/ogg",
        filename="voice.ogg",
        model="whisper-1",
        executor_labels={"location": "local"},
    )

    assert result.text == "hello from audio"
