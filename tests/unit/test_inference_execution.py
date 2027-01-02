"""Service-boundary tests: named and direct inference share exactly one recovery."""

import asyncio
import base64
from contextlib import aclosing

import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from cognis.core.doctor import _grade_check
from cognis.core.speech_streaming import render_speech_stream
from cognis.models.speech import SpeechStreamEvent
from cognis.ownership import SYSTEM_USER_EMAIL
from cognis.providers.llm.errors import LLMStreamProviderError
from cognis.providers.llm.execution import PreparedInference
from cognis.providers.llm.litellm import LiteLLMProvider
from cognis.providers.llm.recovery import active_attempt_budget
from cognis.providers.llm.recovery_policy import NamedRouteConfig
from cognis.providers.llm.route_store import InferenceRouteStore
from cognis.providers.llm.service import LLMService
from cognis.providers.memory.backends import MemoryBackends
from cognis.store.models import Base
from cognis.store.queries import create_llm_provider, upsert_model_routing


def test_json_object_mode_does_not_require_schema_support():
    from cognis.models.config import ModelInfo
    from cognis.providers.llm.execution import validate_request_compatibility
    from cognis.providers.llm.recovery import IncompatibleCandidate

    info = ModelInfo(model_id="gpt-5.3-codex", supports_structured_output=False)
    validate_request_compatibility([], {"response_format": {"type": "json_object"}}, info)
    with pytest.raises(IncompatibleCandidate, match="structured output"):
        validate_request_compatibility([], {"response_format": {"type": "json_schema"}}, info)


@pytest_asyncio.fixture
async def service(tmp_path, usage_capture):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/execution.db")
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with factory() as session:
        for provider_id in ("primary", "backup"):
            await create_llm_provider(
                session,
                provider_id=provider_id,
                display_name=provider_id,
                location="controller",
                backend="litellm",
                owner_email=SYSTEM_USER_EMAIL,
                config={
                    "preset": "openai",
                    "models": [
                        {"model_id": "tts-1"},
                        {"model_id": "gpt-4o-transcribe"},
                        {"model_id": "gpt-4o-mini", "supports_responses_api": False},
                        {"model_id": "text-embedding-3-small", "supports_embedding": True},
                    ],
                },
            )
        await upsert_model_routing(
            session, task_type="default", model="cognis/chat", provider_id=None
        )
        await upsert_model_routing(
            session, task_type="classifier", model="cognis/chat", provider_id=None
        )
        await session.commit()
    await InferenceRouteStore(factory).save(
        NamedRouteConfig(
            name="chat",
            targets=[
                {"provider_id": "primary", "model": "gpt-4o-mini", "priority": 0},
                {"provider_id": "backup", "model": "gpt-4o-mini", "priority": 1},
            ],
            recovery={"max_retries_per_target": 1},
        ),
        owner=SYSTEM_USER_EMAIL,
    )
    yield LLMService(factory, usage_capture=usage_capture)
    await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["tts", "stt"])
@pytest.mark.parametrize("fails", [False, True])
async def test_native_speech_accepts_facade_metadata_without_forwarding_it(
    service, monkeypatch, operation, fails
):
    """Exercise the real backend signature, not a permissive backend mock."""
    calls = []

    async def physical(*args, **kwargs):
        calls.append(kwargs)
        assert not any(key.startswith("_cognis_usage") for key in kwargs["request_kwargs"])
        if fails:
            raise LLMStreamProviderError("Quota exhausted", payload={"category": "quota_exhausted"})
        yield SpeechStreamEvent(type="start")
        yield SpeechStreamEvent(type="done")

    monkeypatch.setattr("cognis.providers.llm.speech_streaming.stream_synthesis", physical)
    monkeypatch.setattr("cognis.providers.llm.speech_streaming.stream_transcription", physical)
    if operation == "tts":
        stream = service.synthesize_stream(
            "Spoken text", model="tts-1", provider_id="primary", voice="alloy"
        )
    else:

        async def audio():
            yield b"\0\0"

        stream = service.transcribe_stream(
            audio(), model="gpt-4o-transcribe", provider_id="primary"
        )
    if fails:
        with pytest.raises(LLMStreamProviderError):
            async for _ in stream:
                pass
    else:
        assert [event["type"] async for event in stream] == ["start", "done"]
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_native_tts_crosses_the_real_recovery_boundary(service, monkeypatch):
    events = [
        SpeechStreamEvent(type="start"),
        *[
            SpeechStreamEvent(
                type="audio",
                sample_offset=index * 16384,
                audio_base64=base64.b64encode(b"\0" * 32768).decode(),
            )
            for index in range(4)
        ],
        SpeechStreamEvent(type="done", sample_offset=65536),
    ]

    async def physical(self, *args, **kwargs):
        for event in events:
            yield event.model_dump()

    monkeypatch.setattr(LiteLLMProvider, "synthesize_stream", physical)
    actual = [
        event
        async for event in service.synthesize_stream(
            "Spoken text",
            model="tts-1",
            provider_id="primary",
            voice="alloy",
        )
    ]
    assert [event["type"] for event in actual] == [event.type for event in events]
    assert actual[1]["audio_base64"] == events[1].audio_base64

    async def recorded():
        for event in actual:
            yield event

    result = await render_speech_stream(recorded(), format="pcm", model="tts-1", voice="alloy")
    assert result.audio_bytes == b"\0" * (4 * 32768)


@pytest.mark.asyncio
async def test_live_stt_ready_precedes_microphone_input(service, monkeypatch):
    received = []

    async def audio():
        received.append(b"\0\0")
        yield b"\0\0"

    async def physical(self, frames, **kwargs):
        yield SpeechStreamEvent(type="start").model_dump()
        async for frame in frames:
            assert frame == b"\0\0"
        yield SpeechStreamEvent(type="transcript", text="A committed utterance.").model_dump()
        yield SpeechStreamEvent(type="done").model_dump()

    monkeypatch.setattr(LiteLLMProvider, "transcribe_stream", physical)
    async with asyncio.timeout(5):
        async with aclosing(
            service.transcribe_stream(
                audio(),
                model="gpt-4o-transcribe",
                provider_id="primary",
            )
        ) as stream:
            assert (await anext(stream))["type"] == "start"
            assert not received
            rest = [event async for event in stream]
    assert [event["type"] for event in rest] == ["transcript", "done"]
    assert received == [b"\0\0"]


@pytest.mark.asyncio
async def test_native_speech_does_not_replay_a_dispatched_candidate(service, monkeypatch):
    await InferenceRouteStore(service.session_factory).save(
        NamedRouteConfig(
            name="speech-no-replay",
            targets=[
                {"provider_id": "primary", "model": "tts-1", "priority": 0},
                {"provider_id": "backup", "model": "tts-1", "priority": 1},
            ],
        ),
        owner=SYSTEM_USER_EMAIL,
    )
    calls = []

    async def physical(self, *args, **kwargs):
        calls.append(kwargs["provider_id"])
        yield SpeechStreamEvent(type="start").model_dump()
        raise OSError("Connection lost after speech dispatch")

    monkeypatch.setattr(LiteLLMProvider, "synthesize_stream", physical)
    with pytest.raises(LLMStreamProviderError):
        _ = [
            event
            async for event in service.synthesize_stream(
                "Spoken text",
                model="cognis/speech-no-replay",
                voice="alloy",
                acting_user_email=SYSTEM_USER_EMAIL,
            )
        ]
    assert calls == ["primary"]


@pytest.mark.asyncio
@pytest.mark.parametrize("fallback", ["fast", "tool_search"])
async def test_compatibility_fallback_signals_bypass_exhausted_transport_recovery(
    service,
    monkeypatch,
    fallback,
):
    from cognis.providers.llm.errors import (
        FastModeFallbackRequired,
        OpenAIToolSearchFallbackRequired,
    )

    await InferenceRouteStore(service.session_factory).save(
        NamedRouteConfig(
            name="compatibility",
            targets=[{"provider_id": "primary", "model": "gpt-4o-mini", "priority": 0}],
            recovery={"max_retries_per_target": 0},
        ),
        owner=SYSTEM_USER_EMAIL,
    )
    signal = (
        FastModeFallbackRequired(
            provider_id="primary", model_id="gpt-4o-mini", reason="unsupported"
        )
        if fallback == "fast"
        else OpenAIToolSearchFallbackRequired(
            provider_id="primary", model_id="gpt-4o-mini", reason="unsupported"
        )
    )
    calls = []

    async def stream(self, messages, model=None, **kwargs):
        calls.append(kwargs["provider_id"])
        raise signal
        yield

    monkeypatch.setattr(LiteLLMProvider, "stream_generate", stream)
    with pytest.raises(type(signal)) as failure:
        _ = [
            chunk
            async for chunk in service.stream_generate(
                [],
                model="cognis/compatibility",
                acting_user_email=SYSTEM_USER_EMAIL,
            )
        ]
    assert failure.value is signal
    assert calls == ["primary"]


@pytest.mark.asyncio
async def test_shared_all_target_limits_reach_stream_and_nonstream_callers(service, monkeypatch):
    from unittest.mock import AsyncMock

    from cognis.providers.llm.errors import classify_llm_exception
    from cognis.providers.llm.execution import build_inference_plan

    request_plan = await build_inference_plan(
        service,
        model="cognis/chat",
        provider_id=None,
        task_type="default",
        owner="alice@cognis.local",
        session_identity=None,
    )
    for candidate, delay in zip(request_plan.candidates, (3600, 1800), strict=True):
        await service.inference_recovery.availability.limit(
            candidate.fingerprint, block_seconds=delay
        )
    transport = AsyncMock(side_effect=AssertionError("blocked provider dispatched"))
    monkeypatch.setattr(LiteLLMProvider, "generate", transport)
    for streaming in (True, False):
        with pytest.raises(LLMStreamProviderError) as failure:
            if streaming:
                _ = [
                    chunk
                    async for chunk in service.stream_generate(
                        [], model="cognis/chat", acting_user_email="alice@cognis.local"
                    )
                ]
            else:
                await service.generate(
                    [], model="cognis/chat", acting_user_email="alice@cognis.local"
                )
        payload = classify_llm_exception(failure.value)
        assert payload["category"] == "rate_limit"
        assert payload["retry_after_seconds"] == 1800
    transport.assert_not_called()


@pytest.mark.asyncio
async def test_stream_retry_fallback_stickiness_and_preparation(service, monkeypatch):
    calls, preparations = [], []
    monkeypatch.setattr("cognis.providers.llm.recovery.compute_delay", lambda *args: 0)

    async def stream(self, messages, model=None, **kwargs):
        assert active_attempt_budget.get() is not None
        calls.append(kwargs["provider_id"])
        assert messages[0]["content"] == kwargs["provider_id"]
        if kwargs["provider_id"] == "primary":
            raise LLMStreamProviderError("unavailable", payload={"category": "provider_5xx"})
        yield {"choices": [{"delta": {"content": "answer"}}]}

    async def prepare(candidate):
        preparations.append(candidate.target.provider_id)
        return PreparedInference([{"role": "user", "content": candidate.target.provider_id}])

    monkeypatch.setattr(LiteLLMProvider, "stream_generate", stream)
    kwargs = {
        "model": "cognis/chat",
        "acting_user_email": "alice@cognis.local",
        "cognis_session_id": "llm-session",
        "cognis_prepare_candidate": prepare,
    }
    result = [chunk async for chunk in service.stream_generate([], **kwargs)]
    assert calls == ["primary", "primary", "backup"]
    assert result[-1]["choices"][0]["delta"]["content"] == "answer"
    assert active_attempt_budget.get() is None
    calls.clear()
    # A later complete request preserves the successful replacement.
    result = [chunk async for chunk in service.stream_generate([], **kwargs)]
    assert calls == ["backup"]


@pytest.mark.asyncio
async def test_an_endpoint_edit_after_planning_keeps_a_stale_target_from_dispatch(
    service, monkeypatch
):
    from datetime import UTC, datetime

    from cognis.providers.llm.discovered_models import provider_revision
    from cognis.store.models import LLMProvider, ProviderModelPresence

    # Only discovery knows "gpt-6.2-terra" on primary, under its current endpoint.
    async with service.session_factory() as session:
        primary = await session.get(LLMProvider, "primary")
        now = datetime.now(UTC)
        session.add(
            ProviderModelPresence(
                provider_id="primary",
                model_id="gpt-6.2-terra",
                first_seen_at=now,
                last_seen_at=now,
                consecutive_misses=0,
                saved_once=False,
                source="live",
                entry={"model_id": "gpt-6.2-terra", "supports_responses_api": False},
                provider_revision=provider_revision(primary),
            )
        )
        await session.commit()
    await InferenceRouteStore(service.session_factory).save(
        NamedRouteConfig(
            name="standard",
            targets=[
                {"provider_id": "primary", "model": "gpt-6.2-terra", "priority": 0},
                {"provider_id": "backup", "model": "gpt-4o-mini", "priority": 1},
            ],
        ),
        owner=SYSTEM_USER_EMAIL,
    )
    calls = []

    async def stream(self, messages, model=None, **kwargs):
        calls.append((kwargs["provider_id"], model))
        yield {"choices": [{"delta": {"content": "answer"}}]}

    monkeypatch.setattr(LiteLLMProvider, "stream_generate", stream)
    plan_request = type(service).inference_plan

    async def planned_then_edited(self, **kwargs):
        plan = await plan_request(self, **kwargs)
        assert [c.target.provider_id for c in plan.candidates] == ["primary", "backup"]
        # The endpoint changes after the plan validated its targets.
        async with self.session_factory() as session:
            row = await session.get(LLMProvider, "primary")
            row.config = {**row.config, "api_base": "https://other.example.org/v1"}
            await session.commit()
        return plan

    monkeypatch.setattr(type(service), "inference_plan", planned_then_edited)
    _ = [
        chunk
        async for chunk in service.stream_generate(
            [{"role": "user", "content": "hi"}], model="cognis/standard"
        )
    ]
    assert calls == [("backup", "gpt-4o-mini")]


@pytest.mark.asyncio
async def test_replayed_tool_input_with_schema_type_union_reaches_provider(service, monkeypatch):
    """A JSON Schema nullable type in prior tool input is data, not a content part."""
    calls = []

    async def stream(self, messages, model=None, **kwargs):
        calls.append(kwargs["provider_id"])
        yield {"choices": [{"delta": {"content": "answer"}}]}

    monkeypatch.setattr(LiteLLMProvider, "stream_generate", stream)
    tool_input = {
        "steps": [
            {
                "tool_call": {
                    "args": {
                        "output_schema": {
                            "type": "object",
                            "properties": {"roaster": {"type": ["string", "null"]}},
                        }
                    }
                }
            }
        ]
    }
    messages = [
        {"role": "user", "content": "Create the workflow."},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {
                    "id": "toolu_workflow",
                    "type": "function",
                    "function": {"name": "create_workflow", "arguments": "{}"},
                }
            ],
            "_anthropic_native_envelope": {
                "native_blocks": [
                    {
                        "type": "tool_use",
                        "id": "toolu_workflow",
                        "name": "create_workflow",
                        "input": tool_input,
                    }
                ]
            },
        },
        {"role": "tool", "tool_call_id": "toolu_workflow", "content": "created"},
    ]

    result = [
        chunk
        async for chunk in service.stream_generate(
            messages, model="gpt-4o-mini", provider_id="primary"
        )
    ]

    assert calls == ["primary"]
    assert result[-1]["choices"][0]["delta"]["content"] == "answer"


@pytest.mark.asyncio
async def test_idle_failback_probe_failure_and_success(service, monkeypatch):
    from cognis.providers.llm.availability import InferenceAvailability

    calls = []
    healthy = False
    monkeypatch.setattr("cognis.providers.llm.recovery.compute_delay", lambda *args: 0)

    async def stream(self, messages, model=None, **kwargs):
        calls.append(kwargs["provider_id"])
        if kwargs["provider_id"] == "primary" and not healthy:
            raise LLMStreamProviderError("busy", payload={"category": "provider_5xx"})
        yield {"choices": [{"delta": {"content": "ok"}}]}

    monkeypatch.setattr(LiteLLMProvider, "stream_generate", stream)
    kwargs = {
        "model": "cognis/chat",
        "acting_user_email": "alice@cognis.local",
        "cognis_session_id": "idle-session",
    }

    async def run():
        return [chunk async for chunk in service.stream_generate([], **kwargs)]

    await run()
    calls.clear()
    for state in service.inference_activity._states.values():
        state["last"] -= 3601
    await run()
    assert calls == ["primary", "backup"]
    calls.clear()
    await run()
    assert calls == ["backup"]
    healthy = True
    calls.clear()
    # Clear only the test circuit; real recovery waits for its cooldown.
    service.inference_recovery.availability = InferenceAvailability()
    for state in service.inference_activity._states.values():
        state["last"] -= 3601
    await run()
    assert calls == ["primary"]
    calls.clear()
    await run()
    assert calls == ["primary"]


@pytest.mark.asyncio
async def test_direct_nonstream_retry_uses_same_budget(service, monkeypatch):
    calls = []
    monkeypatch.setattr("cognis.providers.llm.recovery.compute_delay", lambda *args: 0)

    async def generate(self, messages, **kwargs):
        calls.append(kwargs["provider_id"])
        if len(calls) == 1:
            raise LLMStreamProviderError("unavailable", payload={"category": "provider_5xx"})
        return {"choices": [{"message": {"content": "answer"}}]}

    monkeypatch.setattr(LiteLLMProvider, "generate", generate)
    result = await service.generate([], model="gpt-4o-mini", provider_id="primary", max_retries=1)
    assert calls == ["primary", "primary"]
    assert result["_cognis_inference"]["provider_id"] == "primary"


@pytest.mark.asyncio
async def test_conversation_prefix_request_keeps_its_cache_ttls(service, monkeypatch):
    """A one-shot request on a 1h conversation prefix must still read that cache."""
    from cognis.models.config import ModelInfo
    from cognis.providers.llm.anthropic.contracts import (
        AnthropicAuthPolicy,
        AnthropicLocation,
        AnthropicProtocol,
        AnthropicToolBinding,
        CompiledAnthropicToolBundle,
        ModelInfoCapabilitySnapshot,
        ResolvedAnthropicRequestContext,
    )
    from cognis.providers.llm.anthropic.integration import (
        NATIVE_REQUEST_CONTEXT_KWARG,
        NATIVE_TOOL_BUNDLE_KWARG,
        OFFICIAL_MESSAGES_ENDPOINT,
    )

    sent = []
    info = ModelInfo(
        model_id="gpt-4o-mini",
        supported_cache_ttls=["5m", "1h"],
        primary_cache_ttl="1h",
        auxiliary_cache_ttl="5m",
    )

    async def model_info(self, model, **kwargs):
        return info

    async def generate(self, messages, **kwargs):
        sent.append((messages, kwargs))
        return {"choices": [{"message": {"content": "answer"}}]}

    monkeypatch.setattr(LiteLLMProvider, "get_model_info", model_info)
    monkeypatch.setattr(LiteLLMProvider, "generate", generate)

    def marked(text):
        cache_control = {"type": "ephemeral", "ttl": "1h"}
        return [
            {
                "role": "user",
                "content": [{"type": "text", "text": text, "cache_control": cache_control}],
            }
        ]

    frozen_chain = {
        NATIVE_REQUEST_CONTEXT_KWARG: ResolvedAnthropicRequestContext(
            provider_id="primary",
            model="gpt-4o-mini",
            endpoint=OFFICIAL_MESSAGES_ENDPOINT,
            protocol=AnthropicProtocol.ANTHROPIC_MESSAGES,
            location=AnthropicLocation.CONTROLLER,
            auth_policy=AnthropicAuthPolicy.API_KEY,
            credential_ref=None,
            model_info=ModelInfoCapabilitySnapshot.from_model_info(info),
            thinking_fingerprint="disabled",
            chain_id="source-chain",
        ).to_dict(),
        NATIVE_TOOL_BUNDLE_KWARG: CompiledAnthropicToolBundle(
            wire_tools=(
                {
                    "name": "read",
                    "description": "Read a file",
                    "input_schema": {"type": "object"},
                    "cache_control": {"type": "ephemeral", "ttl": "1h"},
                },
            ),
            bindings=(AnthropicToolBinding("read", "read", "builtin:read", {}),),
        ).to_dict(),
    }

    await service.generate(
        marked("Frozen chain."), model="gpt-4o-mini", provider_id="primary", **frozen_chain
    )
    await service.generate(
        marked("Source breakpoints."),
        model="gpt-4o-mini",
        provider_id="primary",
        cache_breakpoint_index=[{"index": 0, "ttl": "1h"}],
    )
    await service.generate(marked("Auxiliary."), model="gpt-4o-mini", provider_id="primary")

    chain_messages, chain_kwargs = sent[0]
    restored = CompiledAnthropicToolBundle.from_dict(chain_kwargs[NATIVE_TOOL_BUNDLE_KWARG])
    assert restored.wire_tools[0]["cache_control"]["ttl"] == "1h"
    assert chain_messages[0]["content"][0]["cache_control"]["ttl"] == "1h"
    prefix_messages, prefix_kwargs = sent[1]
    assert prefix_kwargs["cache_breakpoint_index"] == [{"index": 0, "ttl": "1h"}]
    assert prefix_messages[0]["content"][0]["cache_control"]["ttl"] == "1h"
    auxiliary_messages = sent[2][0]
    assert auxiliary_messages[0]["content"][0]["cache_control"]["ttl"] == "5m"


@pytest.mark.asyncio
async def test_deadline_survives_separate_anext_tasks(service, monkeypatch):
    async def stream(self, messages, **kwargs):
        yield {"choices": [{"delta": {"content": "partial"}}]}
        await asyncio.sleep(10)
        yield {"choices": [{"delta": {"content": "late"}}]}

    monkeypatch.setattr(LiteLLMProvider, "stream_generate", stream)
    iterator = service.stream_generate([], model="cognis/chat", timeout=0.1)
    assert (await asyncio.create_task(anext(iterator)))["choices"]
    with pytest.raises(TimeoutError):
        await asyncio.create_task(anext(iterator))
    await iterator.aclose()


@pytest.mark.asyncio
async def test_system_role_resolves_same_named_plan(service, monkeypatch):
    calls = []

    async def generate(self, messages, **kwargs):
        calls.append(kwargs["provider_id"])
        return {"choices": []}

    monkeypatch.setattr(LiteLLMProvider, "generate", generate)
    await service.generate([], task_type="classifier")
    assert calls == ["primary"]


@pytest.mark.asyncio
async def test_missing_grade_uses_the_role_binding(service):
    # System agents name cognis/standard; before any plan created that grade the
    # request follows the role like an agent without a model.
    from cognis.providers.llm.execution import build_inference_plan

    plan = await build_inference_plan(
        service,
        model="cognis/standard",
        provider_id=None,
        task_type="default",
        owner=SYSTEM_USER_EMAIL,
        session_identity=None,
    )
    assert [(c.target.provider_id, c.target.model) for c in plan.candidates] == [
        ("primary", "gpt-4o-mini"),
        ("backup", "gpt-4o-mini"),
    ]
    with pytest.raises(ValueError, match="Unknown or unavailable inference route"):
        await build_inference_plan(
            service,
            model="cognis/missing",
            provider_id=None,
            task_type="default",
            owner=SYSTEM_USER_EMAIL,
            session_identity=None,
        )


@pytest.mark.asyncio
async def test_a_binding_to_a_grade_that_does_not_exist_is_refused(service):
    from fastapi import HTTPException
    from sqlalchemy import select

    from cognis.api.models import ModelRoutingUpdateRequest
    from cognis.core.management_access import ManagementActor
    from cognis.core.routing_management import put_bindings
    from cognis.providers.llm.execution import build_inference_plan
    from cognis.store.models import ModelRouting

    admin = ManagementActor(email="admin@example.com", role="admin")

    async def stored() -> dict[str, str]:
        async with service.session_factory() as session:
            rows = await session.scalars(select(ModelRouting))
            return {row.task_type: row.model for row in rows}

    before = await stored()
    request = ModelRoutingUpdateRequest(
        default={"model": "cognis/chat"}, classifier={"model": "cognis/fast"}
    )
    # No plan has created the grade yet: saving a binding to it is refused...
    with pytest.raises(HTTPException) as refused:
        await put_bindings(service.session_factory, service, admin, request)
    assert refused.value.status_code == 422
    assert await stored() == before
    # ...while a request naming it still runs on the role binding.
    plan = await build_inference_plan(
        service,
        model="cognis/fast",
        provider_id=None,
        task_type="default",
        owner=SYSTEM_USER_EMAIL,
        session_identity=None,
    )
    assert [c.target.provider_id for c in plan.candidates] == ["primary", "backup"]

    await InferenceRouteStore(service.session_factory).save(
        NamedRouteConfig(name="fast", targets=[{"provider_id": "backup", "model": "gpt-4o-mini"}]),
        owner=SYSTEM_USER_EMAIL,
    )
    await put_bindings(service.session_factory, service, admin, request)
    assert (await stored())["classifier"] == "cognis/fast"


@pytest.mark.asyncio
async def test_a_grade_resolves_for_whoever_the_request_runs_for(service):
    from sqlalchemy import delete, update

    from cognis.providers.llm.execution import build_inference_plan
    from cognis.store.models import ModelRouting, User

    alice, bob, carol = "alice@example.com", "bob@example.com", "carol@example.com"
    async with service.session_factory() as session:
        session.add_all([User(email=alice), User(email=bob), User(email=carol)])
        await session.commit()
    store = InferenceRouteStore(service.session_factory)
    backup = NamedRouteConfig(name="x", targets=[{"provider_id": "backup", "model": "gpt-4o-mini"}])
    for name in ("fast", "standard", "smart"):
        await store.save(
            NamedRouteConfig(
                name=name, targets=[{"provider_id": "primary", "model": "gpt-4o-mini"}]
            ),
            owner=SYSTEM_USER_EMAIL,
            selection={"kind": "grade", "grade": name, "mode": "auto"},
        )
    # Alice's personal plan made her smart grade; she made a route named "standard"
    # by hand before grades existed, and so did Carol with "fast" and "smart".
    await store.save(
        backup.model_copy(update={"name": "smart"}),
        owner=alice,
        selection={"kind": "grade", "grade": "smart", "mode": "auto", "plan": "openrouter"},
    )
    await store.save(backup.model_copy(update={"name": "standard"}), owner=alice)
    for name in ("fast", "smart"):
        await store.save(backup.model_copy(update={"name": name}), owner=carol)
    # Her own route named like the instance's custom route stays out of its bindings.
    await store.save(
        NamedRouteConfig(name="chat", targets=[{"provider_id": "backup", "model": "gpt-4o-mini"}]),
        owner=alice,
    )
    async with service.session_factory() as session:
        await session.execute(
            update(ModelRouting)
            .where(ModelRouting.task_type == "default")
            .values(model="cognis/smart", selection={"mode": "auto"})
        )
        session.add_all(
            [
                ModelRouting(
                    task_type="attachment_analysis",
                    owner_email=SYSTEM_USER_EMAIL,
                    model="cognis/standard",
                    selection={"mode": "auto"},
                ),
                # A model pinned for a role stays what it is, for everyone.
                ModelRouting(
                    task_type="evaluator",
                    owner_email=SYSTEM_USER_EMAIL,
                    provider_id="primary",
                    model="gpt-4o-mini",
                ),
                # Memory and guardrails serve the instance, never one person.
                ModelRouting(
                    task_type="companion_lite",
                    owner_email=SYSTEM_USER_EMAIL,
                    model="cognis/smart",
                    selection={"mode": "auto"},
                ),
                ModelRouting(
                    task_type="auxiliary_generation",
                    owner_email=SYSTEM_USER_EMAIL,
                    model="cognis/fast",
                    selection={"mode": "auto"},
                ),
            ]
        )
        await session.commit()

    async def providers(owner: str, task_type: str, model: str | None = None) -> list[str]:
        plan = await build_inference_plan(
            service,
            model=model,
            provider_id=None,
            task_type=task_type,
            owner=owner,
            session_identity=None,
        )
        return [candidate.target.provider_id for candidate in plan.candidates]

    # A role bound to a grade uses the acting person's own grade (one their plan made),
    # else the instance's.
    assert await providers(alice, "default") == ["backup"]
    assert await providers(bob, "default") == ["primary"]
    assert await providers(SYSTEM_USER_EMAIL, "default") == ["primary"]
    # A route someone named like a grade by hand never takes over role traffic...
    assert await providers(alice, "attachment_analysis") == ["primary"]
    assert await providers(carol, "auxiliary_generation") == ["primary"]
    assert await providers(carol, "default") == ["primary"]
    # ...while a name the request uses is theirs first, as before grades existed.
    assert await providers(alice, "default", "cognis/standard") == ["backup"]
    assert await providers(carol, "default", "cognis/fast") == ["backup"]
    assert await providers(alice, "default", "cognis/smart") == ["backup"]
    # A custom route keeps resolving where its binding was configured.
    assert await providers(alice, "classifier") == ["primary", "backup"]
    assert await providers(alice, "evaluator") == ["primary"]
    assert await providers(alice, "companion_lite") == ["primary"]

    # Without a binding for the role, its grade serves whoever has one, by the same rule.
    async with service.session_factory() as session:
        await session.execute(delete(ModelRouting).where(ModelRouting.task_type == "default"))
        await session.commit()
    assert await providers(alice, "default") == ["backup"]
    assert await providers(bob, "default") == ["primary"]
    assert await providers(carol, "default") == ["primary"]


def _turn_runner(service, monkeypatch):
    """Run one agent-loop turn on the real service; returns the provider that served it.

    Only the provider call is scripted (``LiteLLMProvider.stream_generate``).
    ``served.usage`` holds the usage attribution of each provider call of the last turn.
    """
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from cognis.providers.llm.usage_binding import USAGE_REQUEST_KEY
    from tests.unit.test_agent_loop import (
        CHAT_POLICY,
        AgentLoop,
        PauseWaiter,
        SessionLock,
        StepContext,
        StepDefinition,
        _FakeContextAssembler,
        _NoopEventBus,
        _NoopGuardrails,
        _NoopRememberQueue,
        _NoopSessionCache,
        _NoopSessionManager,
        _SessionStub,
        _SuccessfulCompactionStrategy,
    )

    calls = []
    usage = []
    content_owners = []

    async def stream(self, messages, model=None, **kwargs):
        calls.append(kwargs["provider_id"])
        usage.append(kwargs[USAGE_REQUEST_KEY].attribution)
        content_owners.append(kwargs.get("cognis_content_owner_email"))
        yield {"choices": [{"delta": {"content": "Done."}}]}
        yield {"choices": [{"delta": {}, "finish_reason": "stop"}]}

    monkeypatch.setattr(LiteLLMProvider, "stream_generate", stream)
    cache = _NoopSessionCache()
    cache.persist_runtime_metadata = AsyncMock()
    loop = AgentLoop(
        providers=SimpleNamespace(
            llm=service, guardrails=_NoopGuardrails(), memory=MemoryBackends({})
        ),
        session_manager=_NoopSessionManager(),
        session_cache=cache,
        context_assembler=_FakeContextAssembler(max_context_tokens=128_000),
        compaction_strategy=_SuccessfulCompactionStrategy(),
        tool_router=SimpleNamespace(),
        remember_queue=_NoopRememberQueue(),
        event_bus=_NoopEventBus(),
        session_lock=SessionLock(),
        pause_waiter=PauseWaiter(),
    )

    async def served(user, agent, *, started_by=None, task_id=None, **extra) -> str | None:
        calls.clear()
        usage.clear()
        content_owners.clear()
        ctx = StepContext(
            **extra,
            step_definition=StepDefinition(name="direct", type="run", prompt=""),
            session=_SessionStub(
                session_id=f"session-{user}-{agent.agent_id}",
                intaris_session_id=f"session-{user}-{agent.agent_id}",
                mnemory_session_id=None,
                user_email=user,
                agent_id=agent.agent_id,
            ),
            conversation=SimpleNamespace(conversation_id=f"conversation-{user}"),
            agent=agent,
            executor_agent=started_by,
            task_id=task_id,
            todos=[],
            policy=CHAT_POLICY,
            user_message="Go on.",
            user_attachments=[],
            attachment_notice=None,
            prior_context=None,
            system_initiated=True,
            is_retry=False,
            workflow_state=None,
            step_run_id=None,
            executor_environment=None,
            cancel_event=None,
            bootstrap_wait_for_intention=False,
            tool_registry=None,
            executor_connection=None,
        )
        output = await loop.run_step(ctx)
        if output.error is not None:
            assert not calls
            return None
        return calls[-1]

    served.usage = usage
    served.content_owners = content_owners
    return served


@pytest.mark.asyncio
async def test_each_persons_turns_run_on_their_own_grades(service, monkeypatch):
    """Alice has her own grades (backup), Bob uses the instance's (primary)."""
    from sqlalchemy import update

    from cognis.models.agent import AgentDefinition
    from cognis.store.models import ModelRouting

    alice, bob = "alice@example.com", "bob@example.com"
    store = InferenceRouteStore(service.session_factory)
    for name in ("fast", "standard", "smart"):
        for owner, provider_id in ((SYSTEM_USER_EMAIL, "primary"), (alice, "backup")):
            await store.save(
                NamedRouteConfig(
                    name=name, targets=[{"provider_id": provider_id, "model": "gpt-4o-mini"}]
                ),
                owner=owner,
                selection={"kind": "grade", "grade": name, "mode": "auto"},
            )
    async with service.session_factory() as session:
        await session.execute(
            update(ModelRouting)
            .where(ModelRouting.task_type == "default")
            .values(model="cognis/smart", selection={"mode": "auto"})
        )
        await session.commit()
    served = _turn_runner(service, monkeypatch)
    alices = AgentDefinition(agent_id="alices-agent", owner_email=alice, name="Alice's")
    bobs = AgentDefinition(agent_id="bobs-agent", owner_email=bob, name="Bob's")
    explore = AgentDefinition(
        agent_id="system:explore",
        owner_email=SYSTEM_USER_EMAIL,
        name="Explore",
        agent_type="secondary",
        is_system=True,
        llm_config={"model": "cognis/standard"},
    )

    # Alice's chat, her unattended task step and the explore agent her turn starts.
    assert await served(alice, alices) == "backup"
    assert await served(alice, alices, task_id="task-1") == "backup"
    assert await served(alice, explore, started_by=alices) == "backup"
    # Bob on the instance's grades.
    assert await served(bob, bobs) == "primary"
    assert await served(bob, explore, started_by=bobs) == "primary"
    # Bob with Alice's shared agent: it works for Alice, so does what it starts.
    assert await served(bob, alices) == "backup"
    assert await served(bob, explore, started_by=alices) == "backup"


async def _alices_own_grade(service) -> str:
    """Alice's own provider serves her smart grade; the instance's uses ``primary``."""
    from sqlalchemy import update

    from cognis.store.models import ModelRouting, User

    alice = "alice@example.com"
    async with service.session_factory() as session:
        session.add_all([User(email=alice), User(email="bob@example.com")])
        await session.flush()
        await create_llm_provider(
            session,
            provider_id="alices",
            display_name="Alice's provider",
            location="controller",
            backend="litellm",
            owner_email=alice,
            config={
                "preset": "openai",
                "models": [{"model_id": "gpt-4o-mini", "supports_responses_api": False}],
            },
        )
        await session.execute(
            update(ModelRouting)
            .where(ModelRouting.task_type == "default")
            .values(model="cognis/smart", selection={"mode": "auto"})
        )
        await session.commit()
    store = InferenceRouteStore(service.session_factory)
    for owner, provider_id in ((SYSTEM_USER_EMAIL, "primary"), (alice, "alices")):
        await store.save(
            NamedRouteConfig(
                name="smart", targets=[{"provider_id": provider_id, "model": "gpt-4o-mini"}]
            ),
            owner=owner,
            selection={"kind": "grade", "grade": "smart", "mode": "auto"},
        )
    return alice


@pytest.mark.asyncio
async def test_a_guest_s_turn_is_accounted_to_the_agent_owner(service, monkeypatch):
    """Usage of Bob's loop iteration on Alice's shared agent is Alice's, started by Bob."""
    from cognis.core.conversation_drivers import LoopTurnScope
    from cognis.models.agent import AgentDefinition

    alice = await _alices_own_grade(service)
    served = _turn_runner(service, monkeypatch)
    alices = AgentDefinition(agent_id="alices-agent", owner_email=alice, name="Alice's")
    loop = LoopTurnScope(driver_id="drv-1", trigger="interval", fire_seq=1, cache_ttl_seconds=300)

    assert await served("bob@example.com", alices, task_id="task-1", loop_scope=loop) == "alices"
    (attribution,) = served.usage
    assert attribution.identity.usage_subject_id == alice
    assert attribution.identity.initiating_actor == "bob@example.com"
    assert attribution.resources.task_id == "task-1"
    assert attribution.purpose == "loop"
    # Files Bob attached to his conversation stay his: the request reads them as his.
    assert served.content_owners == ["bob@example.com"]

    # Her own turn names nobody else.
    assert await served(alice, alices, task_id="task-2") == "alices"
    (attribution,) = served.usage
    assert attribution.identity.usage_subject_id == alice
    assert attribution.identity.initiating_actor == alice
    assert attribution.resources.task_id == "task-2"


@pytest.mark.asyncio
async def test_a_guest_s_artifact_read_analyses_on_the_agent_owner_s_models(service, monkeypatch):
    """Bob's turn on Alice's shared agent reads Bob's image; the model can't see it."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from cognis.core.tool_router import ToolRouter
    from cognis.models.agent import AgentDefinition, AgentPermissions, Permission
    from cognis.models.session import SessionModel
    from cognis.models.tool import ToolCall
    from cognis.providers.llm.usage_binding import USAGE_REQUEST_KEY
    from cognis.providers.llm.usage_scope import UsageExecutionBinding, current_usage_execution
    from cognis.store.models import ModelRouting
    from cognis.tools.registry import ToolRegistry
    from tests.unit.test_tool_router import _ArtifactStore, _Guardrails

    alice, bob = await _alices_own_grade(service), "bob@example.com"
    async with service.session_factory() as session:
        session.add(
            ModelRouting(
                task_type="attachment_analysis",
                owner_email=SYSTEM_USER_EMAIL,
                model="cognis/smart",
                selection={"mode": "auto"},
            )
        )
        await session.commit()

    class _Store(_ArtifactStore):
        async def async_load(self, namespace, object_id, filename):
            return b"png-bytes", "image/png"

    monkeypatch.setattr(
        "cognis.tools.builtin.artifact_tools.get_artifact_record",
        AsyncMock(
            return_value=SimpleNamespace(
                artifact_id="img_bob",
                status="attached",
                owner_email=bob,
                namespace="images",
                object_id="img_bob",
                filename="photo.png",
                mime_type="image/png",
                kind="image",
                size_bytes=9,
            )
        ),
    )
    authorize = AsyncMock(return_value=True)
    monkeypatch.setattr(
        "cognis.core.artifact_access.artifact_authorized_for_conversation", authorize
    )
    analysed = []

    async def generate(self, messages, model=None, **kwargs):
        analysed.append((kwargs["provider_id"], kwargs[USAGE_REQUEST_KEY].attribution))
        return {"choices": [{"message": {"role": "assistant", "content": "A lake."}}]}

    monkeypatch.setattr(LiteLLMProvider, "generate", generate)
    router = ToolRouter(
        guardrails=_Guardrails(),
        llm=service,
        artifact_store=_Store(),
        session_factory=service.session_factory,
    )
    token = current_usage_execution.set(
        UsageExecutionBinding(
            actor=alice,
            initiating_actor=bob,
            session_id="guest-session",
            conversation_id="guest-conversation",
            agent_id="alices-agent",
        )
    )
    try:
        result = await router.execute(
            ToolCall(
                call_id="read-photo",
                name="artifact_read",
                arguments={"artifact_id": "img_bob"},
                # The turn's current model cannot see images.
                runtime_metadata={
                    "acting_owner": alice,
                    "resolved_model": "tts-1",
                    "resolved_provider_id": "primary",
                },
            ),
            SessionModel(
                session_id="guest-session",
                conversation_id="guest-conversation",
                user_email=bob,
                agent_id="alices-agent",
            ),
            AgentDefinition(
                agent_id="alices-agent",
                owner_email=alice,
                name="Alice's",
                permissions=AgentPermissions(tool_permissions={"*": Permission.ALLOW}),
            ),
            ToolRegistry(),
            None,
        )
    finally:
        current_usage_execution.reset(token)
    assert result.is_error is False, result.output
    # Bob's image is read as Bob's...
    assert authorize.await_args.kwargs["owner_email"] == bob
    # ...and analysed on Alice's own model, accounted to her and started by Bob.
    ((provider_id, usage),) = analysed
    assert provider_id == "alices"
    assert usage.identity.usage_subject_id == alice
    assert usage.identity.initiating_actor == bob


@pytest.mark.asyncio
async def test_a_guest_s_turn_compacts_on_the_agent_owner_s_models(service, monkeypatch):
    """Bob talks to Alice's shared agent; the context overflows and is compacted."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from cognis.models.agent import AgentDefinition
    from cognis.providers.llm.errors import MidStreamErrorCategory
    from tests.unit.test_agent_loop import (
        CHAT_POLICY,
        AgentLoop,
        PauseWaiter,
        SessionLock,
        StepContext,
        StepDefinition,
        _FakeContextAssembler,
        _NoopEventBus,
        _NoopGuardrails,
        _NoopRememberQueue,
        _NoopSessionCache,
        _NoopSessionManager,
        _SessionStub,
        _SuccessfulCompactionStrategy,
    )

    alice = await _alices_own_grade(service)
    streamed, summarized = [], []

    async def stream(self, messages, model=None, **kwargs):
        streamed.append(kwargs["provider_id"])
        if len(streamed) == 1:
            raise LLMStreamProviderError(
                "context_length_exceeded",
                payload={
                    "category": MidStreamErrorCategory.CONTEXT_OVERFLOW.value,
                    "code": "context_length_exceeded",
                    "message": "context_length_exceeded",
                },
            )
        yield {"choices": [{"delta": {"content": "Done."}}]}
        yield {"choices": [{"delta": {}, "finish_reason": "stop"}]}

    async def generate(self, messages, model=None, **kwargs):
        summarized.append(kwargs["provider_id"])
        return {"choices": [{"message": {"role": "assistant", "content": "Summary."}}]}

    monkeypatch.setattr(LiteLLMProvider, "stream_generate", stream)
    monkeypatch.setattr(LiteLLMProvider, "generate", generate)
    cache = _NoopSessionCache()
    cache.persist_runtime_metadata = AsyncMock()
    compaction = _SuccessfulCompactionStrategy()
    loop = AgentLoop(
        providers=SimpleNamespace(
            llm=service, guardrails=_NoopGuardrails(), memory=MemoryBackends({})
        ),
        session_manager=_NoopSessionManager(),
        session_cache=cache,
        context_assembler=_FakeContextAssembler(max_context_tokens=128_000),
        compaction_strategy=compaction,
        tool_router=SimpleNamespace(),
        remember_queue=_NoopRememberQueue(),
        event_bus=_NoopEventBus(),
        session_lock=SessionLock(),
        pause_waiter=PauseWaiter(),
    )
    ctx = StepContext(
        step_definition=StepDefinition(name="direct", type="run", prompt=""),
        session=_SessionStub(
            session_id="sess-guest",
            intaris_session_id="sess-guest",
            mnemory_session_id=None,
            user_email="bob@example.com",
            agent_id="alices-agent",
        ),
        conversation=SimpleNamespace(conversation_id="conv-guest"),
        agent=AgentDefinition(agent_id="alices-agent", owner_email=alice, name="Alice's"),
        todos=[],
        policy=CHAT_POLICY,
        user_message="Go on.",
        user_attachments=[],
        attachment_notice=None,
        prior_context=None,
        system_initiated=True,
        is_retry=False,
        workflow_state=None,
        step_run_id=None,
        executor_environment=None,
        cancel_event=None,
        bootstrap_wait_for_intention=False,
        tool_registry=None,
        executor_connection=None,
    )
    output = await loop.run_step(ctx)
    assert output.error is None
    assert compaction.calls == ["provider_context_overflow"]
    assert compaction.summary_errors == []
    # The turn and the summary that compacted it ran on Alice's own model.
    assert summarized == ["alices"]
    assert set(streamed) == {"alices"}


@pytest.mark.asyncio
async def test_a_guest_s_recap_is_accounted_to_the_owner_and_started_by_the_guest(
    service, monkeypatch
):
    """The recap of Bob's chat with Alice's shared agent runs for Alice, started by Bob."""
    from cognis.models.session import ConversationContext, ConversationModel, SessionModel
    from cognis.providers.llm.usage_binding import USAGE_REQUEST_KEY
    from cognis.store.models import ModelRouting
    from tests.unit.test_recap import _service as _recap_service

    alice, bob = await _alices_own_grade(service), "bob@example.com"
    async with service.session_factory() as session:
        session.add(
            ModelRouting(
                task_type="auxiliary_generation",
                owner_email=SYSTEM_USER_EMAIL,
                model="cognis/smart",
                selection={"mode": "auto"},
            )
        )
        await session.commit()
    accounted = []

    async def generate(self, messages, model=None, **kwargs):
        identity = kwargs[USAGE_REQUEST_KEY].attribution.identity
        accounted.append(
            (kwargs["provider_id"], identity.usage_subject_id, identity.initiating_actor)
        )
        return {"choices": [{"message": {"role": "assistant", "content": "We fixed it."}}]}

    monkeypatch.setattr(LiteLLMProvider, "generate", generate)
    recap, providers = _recap_service(
        {},
        [
            {"seq": 1, "type": "user_message", "data": {"content": "Fix it"}},
            {"seq": 2, "type": "assistant_message", "data": {"content": "Fixed it."}},
        ],
    )
    providers.llm = service

    result = await recap.generate(
        ConversationModel(
            conversation_id="conv-recap",
            user_email=bob,
            agent_id="alices-agent",
            context=ConversationContext(type="web"),
        ),
        SessionModel(
            session_id="session-recap",
            conversation_id="conv-recap",
            user_email=bob,
            agent_id="alices-agent",
        ),
        agent_owner_email=alice,
    )

    assert result == "We fixed it."
    assert accounted == [("alices", alice, bob)]


@pytest.mark.asyncio
async def test_a_detached_summary_for_a_guest_runs_on_the_agent_owner_s_models(
    service, monkeypatch
):
    """/compact, idle renewal and handoff prepare and send as the agent's owner."""
    from types import SimpleNamespace

    from cognis.core.detached_inference import detached_summary_request
    from cognis.models.agent import AgentDefinition
    from cognis.providers.llm.usage_binding import USAGE_REQUEST_KEY
    from tests.unit.test_agent_loop import (
        CHAT_POLICY,
        AgentLoop,
        PauseWaiter,
        SessionLock,
        StepContext,
        StepDefinition,
        _FakeContextAssembler,
        _NoopEventBus,
        _NoopGuardrails,
        _NoopRememberQueue,
        _NoopSessionCache,
        _NoopSessionManager,
        _SessionStub,
    )

    alice = await _alices_own_grade(service)
    summarized, accounted = [], []

    async def generate(self, messages, model=None, **kwargs):
        summarized.append(kwargs["provider_id"])
        identity = kwargs[USAGE_REQUEST_KEY].attribution.identity
        accounted.append((identity.usage_subject_id, identity.initiating_actor))
        return {"choices": [{"message": {"role": "assistant", "content": "Summary."}}]}

    monkeypatch.setattr(LiteLLMProvider, "generate", generate)
    assembler = _FakeContextAssembler(max_context_tokens=100_000)

    async def assemble_snapshot(**kwargs):
        return await assembler.assemble(user_message=kwargs["instruction"])

    assembler.assemble_snapshot = assemble_snapshot
    loop = AgentLoop(
        providers=SimpleNamespace(
            llm=service, guardrails=_NoopGuardrails(), memory=MemoryBackends({})
        ),
        session_manager=_NoopSessionManager(),
        session_cache=_NoopSessionCache(),
        context_assembler=assembler,
        compaction_strategy=SimpleNamespace(),
        tool_router=SimpleNamespace(),
        remember_queue=_NoopRememberQueue(),
        event_bus=_NoopEventBus(),
        session_lock=SessionLock(),
        pause_waiter=PauseWaiter(),
    )
    session = _SessionStub(
        session_id="detached-guest",
        intaris_session_id="detached-guest",
        mnemory_session_id=None,
        user_email="bob@example.com",
        agent_id="alices-agent",
        conversation_id="detached-conversation",
    )
    ctx = StepContext(
        step_definition=StepDefinition(name="direct", type="run", prompt=""),
        session=session,
        conversation=SimpleNamespace(conversation_id="detached-conversation"),
        agent=AgentDefinition(agent_id="alices-agent", owner_email=alice, name="Alice's"),
        todos=[],
        policy=CHAT_POLICY,
        user_message="",
        user_attachments=[],
        attachment_notice=None,
        prior_context=None,
        system_initiated=True,
        is_retry=False,
        workflow_state=None,
        step_run_id=None,
        executor_environment=None,
        cancel_event=None,
        bootstrap_wait_for_intention=False,
        tool_registry=None,
        executor_connection=None,
    )

    async def prepare():
        return await loop.prepare_handoff_inference(ctx, None, "Summarize this conversation.")

    prepared = await prepare()
    assert (prepared.provider_id, prepared.acting_owner) == ("alices", alice)
    request = await detached_summary_request(
        providers=SimpleNamespace(llm=service), prepare=prepare, session=session
    )()
    assert await request.summarize() == "Summary."
    assert summarized == ["alices"]
    # Accounted to Alice, whose models ran it, and recorded as started by Bob.
    assert accounted == [(alice, "bob@example.com")]

    # A detached request over the explore session Alice's agent started for Bob
    # finds that agent again from the session's lineage.
    from cognis.core.detached_inference import prepare_detached_inference
    from cognis.models.session import ConversationContext, ConversationModel, SessionModel
    from cognis.store.models import Agent, Conversation, Session

    async with service.session_factory() as db:
        db.add(Agent(agent_id="alices-agent", owner_email=alice, name="Alice's"))
        db.add(
            Conversation(
                conversation_id="conv-parent",
                user_email="bob@example.com",
                agent_id="alices-agent",
                context_type="web",
            )
        )
        await db.flush()
        db.add(
            Session(
                session_id="sess-parent",
                conversation_id="conv-parent",
                user_email="bob@example.com",
                agent_id="alices-agent",
            )
        )
        await db.commit()
    explore = AgentDefinition(
        agent_id="system:explore",
        owner_email=SYSTEM_USER_EMAIL,
        name="Explore",
        agent_type="secondary",
        is_system=True,
        llm_config={"model": "cognis/smart"},
    )

    async def cleanup():
        return None

    async def runtime_factory(*args, **kwargs):
        return SimpleNamespace(
            tool_registry=None,
            executor_environment=None,
            executor_pool=None,
            refresh_executor_pool=None,
            active_executor_id=None,
            cleanup=cleanup,
        )

    loop.session_manager = _NoopSessionManager(service.session_factory)
    child = await prepare_detached_inference(
        agent_loop=loop,
        runtime_factory=runtime_factory,
        conversation=ConversationModel(
            conversation_id="conv-child",
            user_email="bob@example.com",
            agent_id="system:explore",
            context=ConversationContext(type="delegation"),
        ),
        session=SessionModel(
            session_id="sess-child",
            conversation_id="conv-child",
            parent_session_id="sess-parent",
            user_email="bob@example.com",
            agent_id="system:explore",
        ),
        agent=explore,
        snapshot=None,
        instruction="Summarize this conversation.",
    )
    assert (child.provider_id, child.acting_owner) == ("alices", alice)


@pytest.mark.asyncio
async def test_an_instance_without_shared_providers_runs_on_a_personal_plan(
    tmp_path, usage_capture, monkeypatch
):
    """No shared provider, no instance grades: Alice adds her own and works."""
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from sqlalchemy import select

    from cognis.core.conversation_titles import ConversationTitleService
    from cognis.core.management_access import ManagementActor
    from cognis.core.model_plan_management import apply_plan, list_plans
    from cognis.core.model_planner import ModelPlanner
    from cognis.models.agent import AgentDefinition
    from cognis.models.session import EventReadResult
    from cognis.store.models import Agent, Conversation, ModelRouting, User

    alice, bob = "alice@example.com", "bob@example.com"
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/personal.db")
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    async with factory() as session:
        session.add_all([User(email=alice), User(email=bob)])
        await session.flush()
        await create_llm_provider(
            session,
            provider_id="alices-router",
            display_name="Alice's OpenRouter",
            location="controller",
            backend="litellm",
            owner_email=alice,
            config={
                "preset": "openrouter",
                "models": [
                    {"model_id": m, "supports_responses_api": False}
                    for m in (
                        "anthropic/claude-haiku-5.5",
                        "anthropic/claude-sonnet-5.6",
                        "anthropic/claude-opus-5.6",
                    )
                ],
            },
        )
        session.add(Agent(agent_id="alices-agent", owner_email=alice, name="Alice's"))
        session.add(
            Conversation(
                conversation_id="conv-alice",
                user_email=alice,
                agent_id="alices-agent",
                context_type="web",
            )
        )
        await session.commit()
    service = LLMService(factory, usage_capture=usage_capture)
    planner = ModelPlanner(factory)
    setup = SimpleNamespace(planner=planner)

    # The maintenance pass finds nothing the instance offers and writes nothing.
    await planner.reconcile()
    async with factory() as session:
        assert (await session.scalars(select(ModelRouting))).all() == []
    person = ManagementActor(email=alice, role="user")
    listed = await list_plans(setup, person)
    assert listed["system_grades"] == []
    assert "openrouter" in {p["plan_id"] for p in listed["personal_plans"] if p["available"]}
    assert not any(p["available"] for p in listed["plans"])
    await apply_plan(setup, person, "openrouter", scope="user")

    served = _turn_runner(service, monkeypatch)
    alices = AgentDefinition(agent_id="alices-agent", owner_email=alice, name="Alice's")
    bobs = AgentDefinition(agent_id="bobs-agent", owner_email=bob, name="Bob's")
    # Her chat runs on her own grade without any role binding on the instance.
    assert await served(alice, alices) == "alices-router"
    # Bob has nothing of his own and the instance has nothing: he gets no model,
    # never Alice's subscription.
    assert await served(bob, bobs) is None

    titled = []

    async def generate(self, messages, model=None, **kwargs):
        titled.append(kwargs["provider_id"])
        return {"choices": [{"message": {"role": "assistant", "content": "Trip plan"}}]}

    monkeypatch.setattr(LiteLLMProvider, "generate", generate)
    said = {
        "type": "user_message",
        "data": {"role": "user", "source": "user_input", "content": "Plan a trip"},
    }
    guardrails = SimpleNamespace(
        read_events=AsyncMock(
            return_value=EventReadResult(events=[said], last_seq=1, has_more=False)
        )
    )
    titles = ConversationTitleService(factory, guardrails, service, None)
    assert await titles.generate(
        conversation_id="conv-alice",
        session_id="session-alice",
        intaris_session_id="session-alice",
        user_email=alice,
        agent_id="alices-agent",
        agent_owner_email=alice,
    )
    assert titled == ["alices-router"]
    await engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("native", [False, True])
async def test_agent_adopts_fallback_preparation_without_rewriting_configuration(
    service, monkeypatch, native
):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from tests.unit.test_agent_loop import (
        CHAT_POLICY,
        AgentDefinition,
        AgentLoop,
        PauseWaiter,
        SessionLock,
        StepContext,
        StepDefinition,
        _FakeContextAssembler,
        _NoopEventBus,
        _NoopGuardrails,
        _NoopRememberQueue,
        _NoopSessionCache,
        _NoopSessionManager,
        _SessionStub,
    )

    calls = []
    monkeypatch.setattr("cognis.providers.llm.recovery.compute_delay", lambda *args: 0)
    assembler = _FakeContextAssembler(max_context_tokens=100_000)
    if native:
        from copy import deepcopy
        from dataclasses import replace

        from cognis.core import agent_loop as loop_module

        original_exposure = loop_module.prepare_tool_exposure

        def aliased_exposure(**kwargs):
            exposure = original_exposure(**kwargs)
            tools = deepcopy(exposure.tools)
            assert tools
            name = tools[0]["function"]["name"]
            alias = "aliased_" + name
            tools[0]["function"]["name"] = alias
            return replace(
                exposure,
                tools=tools,
                alias_map={**exposure.alias_map, alias: exposure.alias_map.get(name, name)},
            )

        monkeypatch.setattr(loop_module, "prepare_tool_exposure", aliased_exposure)
        from sqlalchemy import update

        from cognis.providers.llm.anthropic.contracts import (
            AnthropicNativeEnvelope,
            CompiledAnthropicToolBundle,
            ResolvedAnthropicRequestContext,
        )
        from cognis.providers.llm.anthropic.integration import (
            NATIVE_REQUEST_CONTEXT_KWARG,
            NATIVE_TOOL_BUNDLE_KWARG,
        )
        from cognis.providers.llm.recovery_policy import RecoveryPolicy, RouteTarget
        from cognis.store.models import LLMProvider

        async with service.session_factory() as session:
            await session.execute(
                update(LLMProvider).values(
                    config={
                        "preset": "anthropic",
                        "auth_config": {"mode": "oauth"},
                        "models": [{"model_id": "claude-opus-4-6"}],
                    }
                )
            )
            await session.commit()
        store = InferenceRouteStore(service.session_factory)
        route = await store.get("cognis/chat", "alice@cognis.local")
        await store.save(
            NamedRouteConfig(
                name="chat",
                targets=[
                    RouteTarget(provider_id="primary", model="claude-opus-4-6"),
                    RouteTarget(provider_id="backup", model="claude-opus-4-6", priority=1),
                ],
                recovery=RecoveryPolicy(max_retries_per_target=0),
            ),
            route_id=route.route_id,
            expected_revision=route.revision,
            owner=SYSTEM_USER_EMAIL,
        )
        info = await service.get_model_info(
            "claude-opus-4-6", provider_id="primary", acting_user_email="alice@cognis.local"
        )
        chain = await service.prepare_anthropic_native_chain(
            model="claude-opus-4-6",
            model_info=info,
            provider_id="primary",
            acting_user_email="alice@cognis.local",
            tools=[],
            alias_map={},
            stable_id_map={},
            argument_alias_map={},
            request_kwargs={},
        )
        context = ResolvedAnthropicRequestContext.from_dict(chain[NATIVE_REQUEST_CONTEXT_KWARG])
        bundle = CompiledAnthropicToolBundle.from_dict(chain[NATIVE_TOOL_BUNDLE_KWARG])
        envelope = AnthropicNativeEnvelope(
            native_blocks=({"type": "text", "text": "Earlier response."},),
            stop_details={},
            usage={},
            pending_client_message_id=None,
            pending_server_message_id=None,
            stop_reason="end_turn",
            bundle_fingerprint=bundle.fingerprint,
            provider_fingerprint=context.chain_id,
            model_fingerprint=context.model,
            thinking_fingerprint=context.thinking_fingerprint,
        ).to_dict()
        original_assemble = assembler.assemble

        async def assemble(**kwargs):
            result = await original_assemble(**kwargs)
            result.messages.insert(
                0,
                {
                    "role": "assistant",
                    "content": "Earlier response.",
                    "_anthropic_native_envelope": envelope,
                },
            )
            return result

        assembler.assemble = assemble

    async def stream(self, messages, model=None, **kwargs):
        calls.append((kwargs["provider_id"], model, messages))
        if kwargs["provider_id"] == "primary":
            if native:
                raise LLMStreamProviderError(
                    "rate limited", payload={"category": "rate_limit", "retry_after_seconds": 3600}
                )
            raise LLMStreamProviderError("unavailable", payload={"category": "provider_5xx"})
        if native:
            from cognis.providers.llm.anthropic.integration import build_native_request
            from cognis.providers.llm.reasoning import apply_reasoning_config

            prepared = build_native_request(
                provider=SimpleNamespace(
                    provider_id="backup",
                    location="controller",
                    config={"preset": "anthropic", "auth_config": {"mode": "oauth"}},
                ),
                model=model,
                model_info=info,
                messages=messages,
                request_kwargs=apply_reasoning_config(
                    kwargs, model_id=model, provider_preset="anthropic", model_info=info
                ).request_kwargs,
                credential_ref="$credential:anthropic-oauth",
            )
            assert prepared is not None
            assert any(m.get("_anthropic_native_envelope") for m in messages)
        yield {"choices": [{"delta": {"content": "Fallback answer."}}]}
        yield {"choices": [{"delta": {}, "finish_reason": "stop"}]}

    monkeypatch.setattr(LiteLLMProvider, "stream_generate", stream)
    cache = _NoopSessionCache()
    cache.persist_runtime_metadata = AsyncMock()
    loop = AgentLoop(
        providers=SimpleNamespace(
            llm=service, guardrails=_NoopGuardrails(), memory=MemoryBackends({})
        ),
        session_manager=_NoopSessionManager(),
        session_cache=cache,
        context_assembler=assembler,
        compaction_strategy=SimpleNamespace(),
        tool_router=SimpleNamespace(),
        remember_queue=_NoopRememberQueue(),
        event_bus=_NoopEventBus(),
        session_lock=SessionLock(),
        pause_waiter=PauseWaiter(),
    )
    agent = AgentDefinition(
        agent_id="routing-agent",
        owner_email="alice@cognis.local",
        name="Routing",
        llm_config={"model": "cognis/chat"},
    )
    ctx = StepContext(
        step_definition=StepDefinition(name="direct", type="run", prompt=""),
        session=_SessionStub(
            session_id="route-session",
            intaris_session_id="route-session",
            mnemory_session_id=None,
            user_email="alice@cognis.local",
            agent_id=agent.agent_id,
        ),
        conversation=SimpleNamespace(conversation_id="route-conversation"),
        agent=agent,
        todos=[],
        policy=CHAT_POLICY,
        user_message="Say hello.",
        user_attachments=[],
        attachment_notice=None,
        prior_context=None,
        system_initiated=True,
        is_retry=False,
        workflow_state=None,
        step_run_id=None,
        executor_environment=None,
        cancel_event=None,
        bootstrap_wait_for_intention=False,
        tool_registry=None,
        executor_connection=None,
    )
    output = await loop.run_step(ctx)
    assert output.error is None
    assert output.summary == "Fallback answer."
    assert [provider for provider, _, _ in calls] == (
        ["primary", "backup"] if native else ["primary", "primary", "backup"]
    )
    assert ctx.current_provider_id == "backup"
    assert ctx.agent.llm_config.model == "cognis/chat"
    assert ctx.runtime_info["inference_target"]["provider_id"] == "backup"
    if native:
        calls.clear()
        output = await loop.run_step(ctx)
        assert output.error is None
        assert [provider for provider, _, _ in calls] == ["backup"]


@pytest.mark.asyncio
@pytest.mark.parametrize("backup_model", ["claude-opus-4-6", "claude-sonnet-4-6"])
async def test_detached_request_moves_to_another_account_of_its_model(
    service, monkeypatch, backup_model
):
    """A summary whose bound account is rate-limited uses the route's other
    account of the same model; another model is never substituted."""
    from types import SimpleNamespace

    from sqlalchemy import update

    from cognis.core.detached_inference import detached_summary_request
    from cognis.providers.llm.anthropic.contracts import (
        AnthropicNativeEnvelope,
        CompiledAnthropicToolBundle,
        ResolvedAnthropicRequestContext,
    )
    from cognis.providers.llm.anthropic.integration import (
        NATIVE_REQUEST_CONTEXT_KWARG,
        NATIVE_TOOL_BUNDLE_KWARG,
        build_native_request,
    )
    from cognis.providers.llm.execution import build_inference_plan
    from cognis.providers.llm.reasoning import apply_reasoning_config
    from cognis.providers.llm.recovery_policy import RecoveryPolicy, RouteTarget
    from cognis.store.models import LLMProvider
    from tests.unit.test_agent_loop import (
        CHAT_POLICY,
        AgentDefinition,
        AgentLoop,
        PauseWaiter,
        SessionLock,
        StepContext,
        StepDefinition,
        _FakeContextAssembler,
        _NoopEventBus,
        _NoopGuardrails,
        _NoopRememberQueue,
        _NoopSessionCache,
        _NoopSessionManager,
        _SessionStub,
    )

    owner = "alice@cognis.local"
    async with service.session_factory() as session:
        await session.execute(
            update(LLMProvider).values(
                config={
                    "preset": "anthropic",
                    "auth_config": {"mode": "oauth"},
                    "models": [{"model_id": "claude-opus-4-6"}, {"model_id": "claude-sonnet-4-6"}],
                }
            )
        )
        await session.commit()
    store = InferenceRouteStore(service.session_factory)
    route = await store.get("cognis/chat", owner)
    await store.save(
        NamedRouteConfig(
            name="chat",
            targets=[
                RouteTarget(provider_id="primary", model="claude-opus-4-6"),
                RouteTarget(provider_id="backup", model=backup_model, priority=1),
            ],
            recovery=RecoveryPolicy(max_retries_per_target=0),
        ),
        route_id=route.route_id,
        expected_revision=route.revision,
        owner=SYSTEM_USER_EMAIL,
    )

    # History answered by the primary account carries its native envelope.
    info = await service.get_model_info(
        "claude-opus-4-6", provider_id="primary", acting_user_email=owner
    )
    chain = await service.prepare_anthropic_native_chain(
        model="claude-opus-4-6",
        model_info=info,
        provider_id="primary",
        acting_user_email=owner,
        tools=[],
        alias_map={},
        stable_id_map={},
        argument_alias_map={},
        request_kwargs={},
    )
    context = ResolvedAnthropicRequestContext.from_dict(chain[NATIVE_REQUEST_CONTEXT_KWARG])
    bundle = CompiledAnthropicToolBundle.from_dict(chain[NATIVE_TOOL_BUNDLE_KWARG])
    envelope = AnthropicNativeEnvelope(
        native_blocks=({"type": "text", "text": "Earlier response."},),
        stop_details={},
        usage={},
        pending_client_message_id=None,
        pending_server_message_id=None,
        stop_reason="end_turn",
        bundle_fingerprint=bundle.fingerprint,
        provider_fingerprint=context.chain_id,
        model_fingerprint=context.model,
        thinking_fingerprint=context.thinking_fingerprint,
    ).to_dict()
    instruction = "Summarize this conversation."
    assembler = _FakeContextAssembler(max_context_tokens=100_000)

    async def assemble_snapshot(**kwargs):
        result = await assembler.assemble(user_message=kwargs["instruction"])
        result.messages.insert(
            0,
            {
                "role": "assistant",
                "content": "Earlier response.",
                "_anthropic_native_envelope": envelope,
            },
        )
        return result

    assembler.assemble_snapshot = assemble_snapshot
    calls = []

    async def generate(self, messages, model=None, **kwargs):
        calls.append((kwargs["provider_id"], model))
        assert any(m.get("_anthropic_native_envelope") for m in messages)
        # The request the backup account receives passes native validation.
        assert build_native_request(
            provider=SimpleNamespace(
                provider_id=kwargs["provider_id"],
                location="controller",
                config={"preset": "anthropic", "auth_config": {"mode": "oauth"}},
            ),
            model=model,
            model_info=info,
            messages=messages,
            request_kwargs=apply_reasoning_config(
                kwargs, model_id=model, provider_preset="anthropic", model_info=info
            ).request_kwargs,
            credential_ref="$credential:anthropic-oauth",
        )
        return {"choices": [{"message": {"role": "assistant", "content": "Summary."}}]}

    monkeypatch.setattr(LiteLLMProvider, "generate", generate)
    loop = AgentLoop(
        providers=SimpleNamespace(
            llm=service, guardrails=_NoopGuardrails(), memory=MemoryBackends({})
        ),
        session_manager=_NoopSessionManager(),
        session_cache=_NoopSessionCache(),
        context_assembler=assembler,
        compaction_strategy=SimpleNamespace(),
        tool_router=SimpleNamespace(),
        remember_queue=_NoopRememberQueue(),
        event_bus=_NoopEventBus(),
        session_lock=SessionLock(),
        pause_waiter=PauseWaiter(),
    )
    agent = AgentDefinition(
        agent_id="routing-agent",
        owner_email=owner,
        name="Routing",
        llm_config={"model": "cognis/chat"},
    )
    session = _SessionStub(
        session_id="detached-session",
        intaris_session_id="detached-session",
        mnemory_session_id=None,
        user_email=owner,
        agent_id=agent.agent_id,
        conversation_id="detached-conversation",
    )
    ctx = StepContext(
        step_definition=StepDefinition(name="direct", type="run", prompt=""),
        session=session,
        conversation=SimpleNamespace(conversation_id="detached-conversation"),
        agent=agent,
        todos=[],
        policy=CHAT_POLICY,
        user_message="",
        user_attachments=[],
        attachment_notice=None,
        prior_context=None,
        system_initiated=True,
        is_retry=False,
        workflow_state=None,
        step_run_id=None,
        executor_environment=None,
        cancel_event=None,
        bootstrap_wait_for_intention=False,
        tool_registry=None,
        executor_connection=None,
    )

    async def prepare():
        return await loop.prepare_handoff_inference(ctx, None, instruction)

    async def summary_request():
        return await detached_summary_request(
            providers=SimpleNamespace(llm=service), prepare=prepare, session=session
        )()

    # The session is bound to the primary account while it serves.
    bound = await summary_request()
    assert await bound.summarize() == "Summary."
    assert calls == [("primary", "claude-opus-4-6")]

    plan = await build_inference_plan(
        service,
        model="cognis/chat",
        provider_id=None,
        task_type="default",
        owner=owner,
        session_identity=None,
    )
    primary = next(c for c in plan.candidates if c.target.provider_id == "primary")
    await service.inference_recovery.availability.limit(primary.fingerprint, block_seconds=3600)
    calls.clear()

    limited = await summary_request()
    # Prepared, and its tail sized, for the bound (primary) target.
    assert (limited.model, limited.provider_id) == ("claude-opus-4-6", "primary")
    if backup_model == "claude-opus-4-6":
        assert await limited.summarize() == "Summary."
        assert calls == [("backup", "claude-opus-4-6")]
    else:
        with pytest.raises(LLMStreamProviderError):
            await limited.summarize()
        assert calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["transcribe", "synthesize"])
@pytest.mark.parametrize("named", [False, True])
async def test_media_service_keeps_adapter_signature_and_selected_target(
    service, monkeypatch, operation, named
):
    from unittest.mock import AsyncMock

    import httpx

    calls = []

    async def credentials(provider, *, sign_in=False):
        return {"api_base": f"https://{provider.provider_id}.test", "api_key": "test-key"}

    async def post(client, url, **kwargs):
        calls.append(url)
        request = httpx.Request("POST", url)
        if operation == "transcribe":
            return httpx.Response(200, json={"text": "transcript"}, request=request)
        return httpx.Response(
            200, content=b"audio", headers={"content-type": "audio/mpeg"}, request=request
        )

    monkeypatch.setattr(service, "_resolve_provider_kwargs", credentials)
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    monkeypatch.setattr(
        "cognis.audio.preprocessing.prepare_audio_for_stt",
        AsyncMock(return_value=(b"audio", "audio/wav", "input.wav")),
    )
    kwargs = (
        {"model": "cognis/chat"} if named else {"model": "gpt-4o-mini", "provider_id": "backup"}
    )
    if operation == "transcribe":
        response = await service.transcribe(
            b"audio", mime_type="audio/wav", filename="input.wav", **kwargs
        )
        assert response.text == "transcript"
    else:
        response = await service.synthesize("hello", voice="alloy", low_latency=True, **kwargs)
        assert response.audio_bytes == b"audio"
    assert len(calls) == 1
    assert calls[0].startswith("https://primary.test" if named else "https://backup.test")


def test_stream_error_keeps_attachment_repair_evidence():
    from cognis.providers.llm.recovery import stream_failure

    payload = {
        "category": "artifact_fetch",
        "artifact_ids": ["img_failed"],
        "artifact_urls": ["https://assets.test/failed.png"],
        "param": "messages.0.content",
    }
    failure = stream_failure({"response_error": payload})
    assert failure is not None
    normalized = failure.to_payload()
    for key, value in payload.items():
        assert normalized[key] == value


@pytest.mark.asyncio
async def test_image_fallback_uses_selected_provider_credentials(service, monkeypatch):
    from types import SimpleNamespace

    import litellm

    calls = []
    monkeypatch.setattr("cognis.providers.llm.recovery.compute_delay", lambda *args: 0)

    async def credentials(provider, *, sign_in=False):
        return {"api_base": f"https://{provider.provider_id}.test", "api_key": "test-key"}

    async def generate(**kwargs):
        calls.append(kwargs["api_base"])
        if kwargs["api_base"] == "https://primary.test":
            raise LLMStreamProviderError("unavailable", payload={"category": "provider_5xx"})
        return SimpleNamespace(data=[{"b64_json": "aW1hZ2U="}])

    monkeypatch.setattr(service, "_resolve_provider_kwargs", credentials)
    monkeypatch.setattr(litellm, "aimage_generation", generate)
    result = await service.image_generate("draw a square", model="cognis/chat")
    assert result.images
    assert calls == ["https://primary.test", "https://primary.test", "https://backup.test"]


@pytest.mark.asyncio
async def test_chat_sdk_has_no_retry_owner_inside_shared_recovery(service, monkeypatch):
    import litellm

    calls = []

    async def completion(**kwargs):
        calls.append(kwargs)
        return litellm.ModelResponse(
            choices=[
                {
                    "message": {"role": "assistant", "content": "done"},
                    "finish_reason": "stop",
                }
            ]
        )

    monkeypatch.setattr(litellm, "acompletion", completion)
    await service.generate(
        [{"role": "user", "content": "hello"}],
        model="gpt-4o-mini",
        provider_id="primary",
        timeout=3.5,
    )
    assert len(calls) == 1
    assert calls[0]["num_retries"] == 0
    assert calls[0]["max_retries"] == 0
    assert calls[0]["timeout"] <= 3.5


@pytest.mark.asyncio
async def test_fallback_candidate_with_an_exhausted_cut_compacts_before_dispatch(
    service, monkeypatch
):
    """A smaller fallback model follows the same exhaustion -> compaction rule."""

    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from cognis.core.context_budget import (
        prompt_serialization_margin_ratio_for_model,
        resolve_context_budget,
    )
    from tests.unit.test_agent_loop import (
        CHAT_POLICY,
        AgentDefinition,
        AgentLoop,
        PauseWaiter,
        SessionLock,
        StepContext,
        StepDefinition,
        _FakeContextAssembler,
        _NoopEventBus,
        _NoopGuardrails,
        _NoopRememberQueue,
        _NoopSessionCache,
        _NoopSessionManager,
        _SessionStub,
        _SuccessfulCompactionStrategy,
    )

    monkeypatch.setattr("cognis.providers.llm.recovery.compute_delay", lambda *args: 0)
    original_info = service.get_model_info

    async def model_info(model, *, provider_id=None, **kwargs):
        info = await original_info(model, provider_id=provider_id, **kwargs)
        if provider_id == "backup":
            return info.model_copy(update={"context_window": 40_000})
        return info

    monkeypatch.setattr(service, "get_model_info", model_info)
    backup_info = await model_info("gpt-4o-mini", provider_id="backup")
    backup_budget = resolve_context_budget(
        max_context_tokens=backup_info.context_window,
        max_input_tokens=backup_info.max_input_tokens,
        agent_max_tokens=None,
        model_max_output_tokens=backup_info.max_output_tokens,
        prompt_serialization_margin_ratio=prompt_serialization_margin_ratio_for_model(
            backup_info, "gpt-4o-mini"
        ),
    ).available_prompt_tokens
    # User text a cut cannot touch. With the system prompt and tool schemas
    # (about 10k tokens) the backup request lands at about 90% of its budget,
    # far below the primary model's trigger. One token per repeated word.
    history = " hello" * int(0.6 * backup_budget)
    assembler = _FakeContextAssembler(max_context_tokens=128_000)
    original_assemble = assembler.assemble
    assemblies = 0

    async def assemble(**kwargs):
        nonlocal assemblies
        assemblies += 1
        result = await original_assemble(**kwargs)
        if assemblies == 1:
            result.messages.insert(0, {"role": "user", "content": history})
        return result

    assembler.assemble = assemble
    calls = []

    async def stream(self, messages, model=None, **kwargs):
        calls.append((kwargs["provider_id"], any(m.get("content") == history for m in messages)))
        if kwargs["provider_id"] == "primary":
            raise LLMStreamProviderError("unavailable", payload={"category": "provider_5xx"})
        yield {"choices": [{"delta": {"content": "Fallback answer."}}]}
        yield {"choices": [{"delta": {}, "finish_reason": "stop"}]}

    monkeypatch.setattr(LiteLLMProvider, "stream_generate", stream)
    summary_providers = []

    async def generate(self, messages, model=None, **kwargs):
        # The summary request uses the selected (primary) target, which is down.
        summary_providers.append(kwargs["provider_id"])
        raise LLMStreamProviderError("unavailable", payload={"category": "provider_5xx"})

    monkeypatch.setattr(LiteLLMProvider, "generate", generate)
    cache = _NoopSessionCache()
    cache.persist_runtime_metadata = AsyncMock()
    compaction = _SuccessfulCompactionStrategy()
    loop = AgentLoop(
        providers=SimpleNamespace(
            llm=service, guardrails=_NoopGuardrails(), memory=MemoryBackends({})
        ),
        session_manager=_NoopSessionManager(),
        session_cache=cache,
        context_assembler=assembler,
        compaction_strategy=compaction,
        tool_router=SimpleNamespace(),
        remember_queue=_NoopRememberQueue(),
        event_bus=_NoopEventBus(),
        session_lock=SessionLock(),
        pause_waiter=PauseWaiter(),
    )
    agent = AgentDefinition(
        agent_id="routing-agent",
        owner_email="alice@cognis.local",
        name="Routing",
        llm_config={"model": "cognis/chat"},
    )
    ctx = StepContext(
        step_definition=StepDefinition(name="direct", type="run", prompt=""),
        session=_SessionStub(
            session_id="fallback-session",
            intaris_session_id="fallback-session",
            mnemory_session_id=None,
            user_email="alice@cognis.local",
            agent_id=agent.agent_id,
        ),
        conversation=SimpleNamespace(conversation_id="fallback-conversation"),
        agent=agent,
        todos=[],
        policy=CHAT_POLICY,
        user_message="Continue.",
        user_attachments=[],
        attachment_notice=None,
        prior_context=None,
        system_initiated=True,
        is_retry=False,
        workflow_state=None,
        step_run_id=None,
        executor_environment=None,
        cancel_event=None,
        bootstrap_wait_for_intention=False,
        tool_registry=None,
        executor_connection=None,
    )

    output = await loop.run_step(ctx)

    assert output.error is None
    assert output.summary == "Fallback answer."
    assert compaction.calls == ["pre_model_pressure"]
    assert set(summary_providers) == {"primary"}
    assert len(compaction.summary_errors) == 1
    # The exhausted fallback request was never sent; after compaction the
    # backup model answers from the compacted history.
    assert ("backup", True) not in calls
    assert calls[-1] == ("backup", False)


@pytest.mark.asyncio
async def test_leaving_an_answer_ends_the_provider_request(service, monkeypatch):
    """A stopped answer must not go on until the garbage collector finds it."""
    ended = False

    async def physical(*_args, **_kwargs):
        nonlocal ended
        try:
            while True:
                yield {"choices": [{"delta": {"content": "more"}}]}
        finally:
            await asyncio.sleep(0)
            ended = True

    monkeypatch.setattr(LiteLLMProvider, "stream_generate", physical)
    stream = service.stream_generate(
        [{"role": "user", "content": "hi"}], model="gpt-4o-mini", provider_id="primary"
    )
    await anext(stream)
    await stream.aclose()
    assert ended


@pytest.mark.asyncio
async def test_a_paused_native_turn_does_not_move_to_another_account(service, monkeypatch):
    """A paused provider turn continues only on the account that paused it.

    Ordinary native history may move to another account of the same model; the
    continuation of a pause_turn may not, so recovery refuses the backup account.
    """
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    from sqlalchemy import update

    from cognis.providers.llm.anthropic.contracts import AnthropicNativeEnvelope
    from cognis.providers.llm.anthropic.integration import (
        NATIVE_REQUEST_CONTEXT_KWARG,
        NATIVE_TOOL_BUNDLE_KWARG,
    )
    from cognis.providers.llm.recovery_policy import RecoveryPolicy, RouteTarget
    from cognis.store.models import LLMProvider
    from tests.unit.test_agent_loop import (
        CHAT_POLICY,
        AgentDefinition,
        AgentLoop,
        PauseWaiter,
        SessionLock,
        StepContext,
        StepDefinition,
        _FakeContextAssembler,
        _NoopEventBus,
        _NoopGuardrails,
        _NoopRememberQueue,
        _NoopSessionCache,
        _NoopSessionManager,
        _SessionStub,
    )

    monkeypatch.setattr("cognis.providers.llm.recovery.compute_delay", lambda *args: 0)
    async with service.session_factory() as session:
        await session.execute(
            update(LLMProvider).values(
                config={
                    "preset": "anthropic",
                    "auth_config": {"mode": "oauth"},
                    "models": [{"model_id": "claude-opus-4-6", "supports_pause_turn": True}],
                }
            )
        )
        await session.commit()
    store = InferenceRouteStore(service.session_factory)
    route = await store.get("cognis/chat", "alice@cognis.local")
    await store.save(
        NamedRouteConfig(
            name="chat",
            targets=[
                RouteTarget(provider_id="primary", model="claude-opus-4-6"),
                RouteTarget(provider_id="backup", model="claude-opus-4-6", priority=1),
            ],
            recovery=RecoveryPolicy(max_retries_per_target=0),
        ),
        route_id=route.route_id,
        expected_revision=route.revision,
        owner=SYSTEM_USER_EMAIL,
    )
    calls = []

    async def stream(self, messages, model=None, **kwargs):
        calls.append(kwargs["provider_id"])
        if len(calls) > 1:
            if kwargs["provider_id"] == "primary":
                raise LLMStreamProviderError(
                    "rate limited", payload={"category": "rate_limit", "retry_after_seconds": 3600}
                )
            yield {"choices": [{"delta": {"content": "Found it."}, "finish_reason": "stop"}]}
            return
        context = kwargs[NATIVE_REQUEST_CONTEXT_KWARG]
        envelope = AnthropicNativeEnvelope(
            native_blocks=({"type": "text", "text": "Searching."},),
            stop_reason="pause_turn",
            stop_details={},
            usage={},
            pending_client_message_id=None,
            pending_server_message_id=None,
            bundle_fingerprint=kwargs[NATIVE_TOOL_BUNDLE_KWARG]["fingerprint"],
            provider_fingerprint=context["chain_id"],
            model_fingerprint=context["model"],
            thinking_fingerprint=context["thinking_fingerprint"],
        ).to_dict()
        yield {
            "choices": [{"delta": {"content": "Searching."}, "finish_reason": "stop"}],
            "anthropic_native_envelope": envelope,
        }

    monkeypatch.setattr(LiteLLMProvider, "stream_generate", stream)
    cache = _NoopSessionCache()
    cache.persist_runtime_metadata = AsyncMock()
    loop = AgentLoop(
        providers=SimpleNamespace(
            llm=service, guardrails=_NoopGuardrails(), memory=MemoryBackends({})
        ),
        session_manager=_NoopSessionManager(),
        session_cache=cache,
        context_assembler=_FakeContextAssembler(max_context_tokens=100_000),
        compaction_strategy=SimpleNamespace(),
        tool_router=SimpleNamespace(),
        remember_queue=_NoopRememberQueue(),
        event_bus=_NoopEventBus(),
        session_lock=SessionLock(),
        pause_waiter=PauseWaiter(),
    )
    agent = AgentDefinition(
        agent_id="routing-agent",
        owner_email="alice@cognis.local",
        name="Routing",
        llm_config={"model": "cognis/chat"},
    )
    ctx = StepContext(
        step_definition=StepDefinition(name="direct", type="run", prompt=""),
        session=_SessionStub(
            session_id="paused-session",
            intaris_session_id="paused-session",
            mnemory_session_id=None,
            user_email="alice@cognis.local",
            agent_id=agent.agent_id,
        ),
        conversation=SimpleNamespace(conversation_id="paused-conversation"),
        agent=agent,
        todos=[],
        policy=CHAT_POLICY,
        user_message="Search the web.",
        user_attachments=[],
        attachment_notice=None,
        prior_context=None,
        system_initiated=True,
        is_retry=False,
        workflow_state=None,
        step_run_id=None,
        executor_environment=None,
        cancel_event=None,
        bootstrap_wait_for_intention=False,
        tool_registry=None,
        executor_connection=None,
    )

    output = await loop.run_step(ctx)

    assert "backup" not in calls
    assert calls[:2] == ["primary", "primary"]
    assert output.error is not None
    assert "Found it." not in (output.content or "")


@pytest.mark.asyncio
async def test_a_doctor_grade_check_is_one_request_to_the_first_target(service, monkeypatch):
    calls = []
    purposes = []
    open_request = service.usage_capture.request

    def booked(**kwargs):
        purposes.append(kwargs["attribution"].purpose)
        return open_request(**kwargs)

    monkeypatch.setattr(service.usage_capture, "request", booked)

    async def upstream(**kwargs):
        calls.append(kwargs["model"])
        raise LLMStreamProviderError("unavailable", payload={"category": "provider_5xx"})

    monkeypatch.setattr("litellm.acompletion", upstream)
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic")
    await InferenceRouteStore(service.session_factory).save(
        NamedRouteConfig(
            name="smart",
            targets=[
                {"provider_id": "backup", "model": "gpt-4o-mini", "priority": 1},
                {"provider_id": "primary", "model": "gpt-4o-mini", "priority": 0},
            ],
        ),
        owner=SYSTEM_USER_EMAIL,
    )

    [check] = await _grade_check("smart", service, "alice@example.com")()

    assert (check.status, check.code, check.provider_id) == ("failed", "model_failed", "primary")
    assert len(calls) == 1
    assert purposes == ["doctor"]
