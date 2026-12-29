"""Structured artifact analysis at the tool and deterministic workflow boundaries."""

from __future__ import annotations

import json
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from PIL import Image, ImageDraw
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from cognis.artifacts.store import ArtifactStore, ArtifactStoreConfig
from cognis.models.task import TaskStatus
from cognis.models.tool import ToolResult
from cognis.models.workflow import StepDefinition, Workflow
from cognis.providers.llm.codex import CodexAuth
from cognis.providers.llm.codex_transport import DirectCodexTransport
from cognis.providers.llm.service import LLMService
from cognis.store.models import Base, LLMProvider
from cognis.store.queries import create_artifact_record, create_conversation, create_session
from cognis.tools.builtin.artifact_tools import ARTIFACT_READ_TOOL, handle_artifact_tool
from cognis.tools.registry import RegisteredTool, ToolRegistry
from tests.unit.test_workflow_deterministic_execution import _engine_runtime, _mock_tool_runtime

SCHEMA = {
    "type": "object",
    "properties": {
        "roaster": {"type": "string", "maxLength": 80},
        "weight": {"type": "integer", "minimum": 1, "maximum": 1000},
        "origin": {"type": ["string", "null"]},
        "roast_date": {"type": "string", "nullable": True},
        "process": {"type": "string", "enum": ["washed", "natural"]},
    },
    "required": ["roaster", "weight", "origin", "roast_date", "process"],
}
DATA = {
    "roaster": "Synthetic Coffee",
    "weight": 250,
    "origin": "Kenya",
    "roast_date": None,
    "process": "washed",
}


@pytest.fixture
async def analysis_runtime(tmp_path):
    db, factory, engine, task, _ = await _engine_runtime(tmp_path)
    store = ArtifactStore(
        ArtifactStoreConfig(
            path=str(tmp_path / "artifacts"),
            base_url="https://cognis.test",
            signing_secret="test-secret",
        )
    )
    image = Image.new("RGB", (600, 240), "white")
    ImageDraw.Draw(image).text(
        (20, 20),
        "Synthetic Coffee\nKenya / washed\n250 g\nRoast date: unreadable",
        fill="black",
    )
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    content = buffer.getvalue()
    store.save("attachments", "structured-label", "label.png", content, "image/png")
    async with factory() as session:
        await create_conversation(
            session,
            task.created_by,
            task.agent_id,
            "web",
            conversation_id="conversation-1",
        )
        await create_session(
            session,
            "conversation-1",
            task.created_by,
            task.agent_id,
            session_id="session-1",
        )
        row = await create_artifact_record(
            session,
            artifact_id=f"art_{uuid4().hex}",
            purpose="chat_input",
            owner_email=task.created_by,
            owner_agent_id=task.agent_id,
            namespace="attachments",
            object_id="structured-label",
            filename="label.png",
            mime_type="image/png",
            kind="image",
            size_bytes=len(content),
            status="attached",
        )
        await session.commit()
        artifact_id = row.artifact_id
    llm = SimpleNamespace(
        get_model_info=AsyncMock(
            return_value=SimpleNamespace(
                supports_vision=True,
                supports_structured_output=True,
            )
        ),
        generate=AsyncMock(),
    )

    async def read(arguments, *, current_model="vision"):
        return await handle_artifact_tool(
            "artifact_read",
            {"artifact_id": artifact_id, **arguments},
            llm=llm,
            artifact_store=store,
            session_factory=factory,
            user_email=task.created_by,
            current_model=current_model,
            runtime_metadata={"agent_id": task.agent_id},
        )

    try:
        yield SimpleNamespace(
            read=read,
            llm=llm,
            engine=engine,
            task=task,
            artifact_id=artifact_id,
        )
    finally:
        await db.dispose()


def completion(text):
    return {"choices": [{"message": {"content": text}}]}


@pytest.mark.asyncio
@pytest.mark.parametrize("structured_support", [True, False])
async def test_valid_analysis(analysis_runtime, structured_support):
    runtime = analysis_runtime
    runtime.llm.get_model_info.return_value.supports_structured_output = structured_support
    runtime.llm.generate.return_value = completion(json.dumps(DATA))
    result = await runtime.read({"output_schema": SCHEMA, "prompt": "Extract the coffee label."})
    assert not result.is_error
    assert json.loads(result.output) == {
        "data": DATA,
        "summary": "Validated structured analysis of label.png.",
    }
    assert not result.attachments


@pytest.mark.asyncio
@pytest.mark.parametrize("second_valid", [True, False])
async def test_invalid_analysis_retry(analysis_runtime, second_valid):
    runtime = analysis_runtime
    runtime.llm.generate.side_effect = [
        completion(json.dumps({**DATA, "weight": "250"})),
        completion(json.dumps(DATA) if second_valid else "not JSON"),
    ]
    result = await runtime.read({"output_schema": SCHEMA})
    assert result.is_error is not second_valid
    if second_valid:
        assert json.loads(result.output)["data"] == DATA
    else:
        assert "failed validation after two attempts" in result.output
        assert "Synthetic Coffee" not in result.output


@pytest.mark.asyncio
async def test_lazy_reference_preserves_json(analysis_runtime, monkeypatch):
    runtime = analysis_runtime
    runtime.llm.generate.return_value = completion(json.dumps(DATA))
    monkeypatch.setattr(
        "cognis.tools.builtin.artifact_tools.materialize_tool_artifact_ref",
        AsyncMock(
            return_value=ToolResult(
                output="Materialized image",
                metadata={"artifact_id": runtime.artifact_id},
            )
        ),
    )
    result = await runtime.read(
        {
            "artifact_id": "tool_artifact:call-label:media:1",
            "output_schema": SCHEMA,
        }
    )
    assert not result.is_error
    assert json.loads(result.output)["data"] == DATA
    assert result.metadata["materialized_artifact_id"] == runtime.artifact_id


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "schema",
    [
        {"type": "object", "$ref": "https://untrusted.invalid/schema"},
        {"type": "object", "properties": {str(i): {"type": "string"} for i in range(65)}},
        {"type": "object", "description": "a" * 16_384},
        {"type": "object", "properties": {"weight": {"type": "integer", "minimum": "one"}}},
        {"type": "object", "properties": {"value": {"type": "string", "pattern": ".*"}}},
        None,
    ],
)
async def test_rejected_schema(analysis_runtime, schema):
    result = await analysis_runtime.read({"output_schema": schema})
    assert result.is_error
    assert "schema" in result.output.lower()


@pytest.mark.asyncio
async def test_rejected_deep_schema(analysis_runtime):
    schema = {"type": "string"}
    for _ in range(8):
        schema = {"type": "object", "properties": {"nested": schema}}
    result = await analysis_runtime.read({"output_schema": schema})
    assert result.is_error
    assert "exceeds depth 8" in result.output


@pytest.mark.asyncio
async def test_no_schema_retains_native_handoff(analysis_runtime):
    result = await analysis_runtime.read({"prompt": "Read the label"})
    assert not result.is_error
    assert "Prepared artifact 'label.png' for native model inspection" in result.output
    assert result.metadata["native_attachment"]


@pytest.mark.asyncio
async def test_no_schema_retains_analysis_text(analysis_runtime, monkeypatch):
    monkeypatch.setattr(
        "cognis.tools.builtin.artifact_tools._get_attachment_analysis_route",
        AsyncMock(return_value=("vision", None)),
    )
    analysis_runtime.llm.generate.return_value = completion("A coffee label.")
    result = await analysis_runtime.read({}, current_model=None)
    assert not result.is_error
    assert result.output == "A coffee label."


@pytest.mark.asyncio
async def test_deterministic_analysis_maps_to_next_step(analysis_runtime, monkeypatch):
    runtime = analysis_runtime
    runtime.llm.generate.return_value = completion(json.dumps(DATA))
    registry = ToolRegistry()
    registry.register(RegisteredTool(definition=ARTIFACT_READ_TOOL))
    _mock_tool_runtime(runtime.engine, monkeypatch, registry)

    async def dispatch(ctx, call):
        return await runtime.read(call.arguments)

    monkeypatch.setattr(runtime.engine._agent_loop, "execute_controller_tool", dispatch)
    workflow = Workflow(
        workflow_id="structured-analysis",
        name="Structured label",
        defaults={"evaluate": False},
        steps=[
            StepDefinition(
                name="extract",
                type="tool_call",
                tool_call={
                    "tool": "artifact_read",
                    "args": {"artifact_id": runtime.artifact_id, "output_schema": SCHEMA},
                    "outputs": {"roaster": "{{ result.value.data.roaster }}"},
                },
            ),
            StepDefinition(
                name="finish",
                type="complete",
                complete={"summary": "Roaster: {{ steps.extract.outputs.roaster }}"},
            ),
        ],
    )
    result = await runtime.engine.execute_workflow(runtime.task, workflow)
    assert result.status == TaskStatus.COMPLETED
    assert result.workflow_state.step_outputs["extract"]["outputs"] == {
        "roaster": "Synthetic Coffee",
    }
    assert result.result_summary == "Roaster: Synthetic Coffee"


OPTIONAL_SCHEMA = {
    "type": "object",
    "properties": {
        **SCHEMA["properties"],
        "roast_level": {"type": "string", "enum": ["light", "dark"], "description": "Printed."},
        "notes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"note": {"type": "string"}, "page": {"type": "integer"}},
                "required": ["note"],
            },
        },
    },
    "required": SCHEMA["required"],
}


@pytest.fixture
async def codex(analysis_runtime, tmp_path, monkeypatch, usage_capture):
    """The real provider stack over a scripted Codex backend; no request leaves the process."""
    db = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/codex.db")
    async with db.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(db, expire_on_commit=False)
    async with factory() as session:
        session.add(
            LLMProvider(
                provider_id="codex",
                display_name="ChatGPT Subscription",
                location="controller",
                backend="litellm",
                # A saved catalogue entry names the capabilities it was discovered with.
                config={
                    "preset": "chatgpt",
                    "codex_transport": "direct",
                    "models": [{"model_id": "gpt-6-luna", "supports_responses_api": True}],
                },
                status="active",
            )
        )
        await session.commit()
    backend = SimpleNamespace(formats=[], answer=None)

    def handle(request):
        text_format = json.loads(request.content)["text"]["format"]
        backend.formats.append(text_format)
        answer = backend.answer(text_format)
        if isinstance(answer, httpx.Response):
            return answer
        events = [
            {"type": "response.output_item.added", "item": {"type": "message", "id": "m"}},
            {"type": "response.output_text.delta", "item_id": "m", "delta": json.dumps(answer)},
            {"type": "response.completed", "response": {"status": "completed"}},
        ]
        return httpx.Response(200, text="".join(f"data: {json.dumps(e)}\n\n" for e in events))

    async def auth(self, row):
        return CodexAuth(access_token="synthetic", account_id="synthetic")

    client = httpx.AsyncClient(transport=httpx.MockTransport(handle))
    monkeypatch.setattr(LLMService, "_chatgpt_codex_auth", auth)
    monkeypatch.setattr(DirectCodexTransport, "_http_client", lambda self: client)
    service = LLMService(factory, usage_capture=usage_capture)
    monkeypatch.setattr(
        "cognis.tools.builtin.artifact_tools._get_attachment_analysis_route",
        AsyncMock(return_value=("gpt-6-luna", "codex")),
    )
    analysis_runtime.llm.generate = service.generate
    analysis_runtime.llm.get_model_info = service.get_model_info

    async def read(schema):
        return await analysis_runtime.read(
            {"output_schema": schema, "prompt": "Extract the coffee label."}, current_model=None
        )

    backend.read = read
    try:
        yield backend
    finally:
        await service.aclose()
        await db.dispose()


def constrained_only_by_a_strict_schema(answer):
    """A model that wraps its answer unless the format forces the fields to the root."""
    return lambda sent: answer if sent.get("strict") else {"properties": answer}


@pytest.mark.asyncio
async def test_codex_is_held_to_the_requested_fields(codex):
    # The model says null for what it did not find; the caller sees such an optional field as absent.
    codex.answer = constrained_only_by_a_strict_schema(
        {**DATA, "roast_level": None, "notes": [{"note": "Berries", "page": None}]}
    )
    result = await codex.read(OPTIONAL_SCHEMA)

    assert not result.is_error, result.output
    assert json.loads(result.output)["data"] == {**DATA, "notes": [{"note": "Berries"}]}
    assert codex.formats == [
        {
            "type": "json_schema",
            "name": "artifact_analysis",
            "strict": True,
            "schema": {
                "type": "object",
                "properties": {
                    "roaster": {"type": "string"},
                    "weight": {"type": "integer", "minimum": 1, "maximum": 1000},
                    "origin": {"type": ["string", "null"]},
                    "roast_date": {"type": ["string", "null"]},
                    "process": {"type": "string", "enum": ["washed", "natural"]},
                    "roast_level": {
                        "type": ["string", "null"],
                        "enum": ["light", "dark", None],
                        "description": "Printed.",
                    },
                    "notes": {
                        "type": ["array", "null"],
                        "items": {
                            "type": "object",
                            "properties": {
                                "note": {"type": "string"},
                                "page": {"type": ["integer", "null"]},
                            },
                            "required": ["note", "page"],
                            "additionalProperties": False,
                        },
                    },
                },
                "required": [*SCHEMA["required"], "roast_level", "notes"],
                "additionalProperties": False,
            },
        }
    ]


@pytest.mark.asyncio
async def test_a_format_the_backend_refuses_ends_where_it_did_before(codex):
    refusal = {
        "error": {
            "message": "Invalid schema for response_format 'artifact_analysis': "
            "In context=('properties', 'roaster'), 'length' is not permitted.",
            "type": "invalid_request_error",
            "param": "text.format.schema",
            "code": "invalid_json_schema",
        }
    }
    codex.answer = lambda sent: (
        httpx.Response(400, json=refusal) if sent["type"] == "json_schema" else DATA
    )
    result = await codex.read(SCHEMA)
    assert not result.is_error, result.output
    assert json.loads(result.output)["data"] == DATA
    assert codex.formats[-1] == {"type": "json_object"}


@pytest.mark.asyncio
async def test_another_refused_request_is_not_repeated(codex):
    codex.answer = lambda sent: httpx.Response(
        400, json={"error": {"message": "Image is too small", "code": "invalid_image"}}
    )
    result = await codex.read(SCHEMA)
    assert result.is_error
    assert len(codex.formats) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "open_part",
    [
        {"type": "object"},
        {"type": "array"},
        {"type": "object", "properties": {"id": {"type": "string"}}, "enum": [{"id": "A"}, {}]},
    ],
    ids=["any-object", "any-list", "listed-objects"],
)
async def test_a_schema_that_cannot_be_strict_is_sent_as_before(codex, open_part):
    schema = {**SCHEMA, "properties": {**SCHEMA["properties"], "extra": open_part}}
    codex.answer = lambda sent: DATA
    result = await codex.read(schema)
    assert not result.is_error, result.output
    assert not codex.formats[0].get("strict")


@pytest.mark.asyncio
async def test_the_log_tells_the_shape_of_an_invalid_answer_without_its_content(codex, caplog):
    codex.answer = lambda sent: {"synthetic-key": DATA}
    with caplog.at_level("WARNING", logger="cognis.tools.builtin.artifact_tools"):
        result = await codex.read(SCHEMA)
    assert result.is_error
    shapes = [
        record.extra_data
        for record in caplog.records
        if record.message == "Structured analysis answer failed validation"
    ]
    assert [shape["attempt"] for shape in shapes] == [1, 2]
    for shape in shapes:
        assert shape["root_type"] == "object"
        assert shape["root_keys"] == 1
        assert shape["required_missing"] == 5
        assert shape["required_one_level_deeper"] is True
        assert "synthetic-key" not in repr(shape)
        assert "Kenya" not in repr(shape)


@pytest.mark.asyncio
@pytest.mark.parametrize(("transport", "supported"), [("direct", True), ("litellm", False)])
async def test_only_the_direct_codex_transport_carries_a_schema(
    tmp_path, usage_capture, transport, supported
):
    db = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/transport.db")
    async with db.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(db, expire_on_commit=False)
    async with factory() as session:
        session.add(
            LLMProvider(
                provider_id="codex",
                display_name="ChatGPT Subscription",
                location="controller",
                backend="litellm",
                config={"preset": "chatgpt", "codex_transport": transport},
                status="active",
            )
        )
        await session.commit()
    service = LLMService(factory, usage_capture=usage_capture)
    info = await service.get_model_info("gpt-6-luna", provider_id="codex")
    await service.aclose()
    await db.dispose()
    assert info.supports_structured_output is supported
