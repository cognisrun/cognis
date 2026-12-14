"""Cache breakpoints at the native Anthropic request boundary.

Drives ``LLMService.stream_generate`` against a recording HTTP mock, so the
assertions see the JSON body Anthropic would receive. Anthropic caches the
prompt prefix up to a block carrying ``cache_control``; a request without a
message breakpoint reads only the system and tool prefix and writes nothing.
"""

from __future__ import annotations

import base64
import io
import json
from typing import Any

import httpx
import pytest
from PIL import Image

from cognis.providers.llm.anthropic.transport import AnthropicMessagesClient
from cognis.providers.llm.litellm import LiteLLMProvider
from cognis.providers.llm.service import LLMService
from cognis.store.database import create_engine, create_session_factory
from cognis.store.models import Base, LLMProvider

MODEL = "claude-opus-5-5"


def _streamed_answer() -> str:
    events = [
        {
            "type": "message_start",
            "message": {
                "id": "msg_1",
                "model": MODEL,
                "content": [],
                "usage": {"input_tokens": 3, "output_tokens": 0},
            },
        },
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "ok"}},
        {"type": "content_block_stop", "index": 0},
        {
            "type": "message_delta",
            "delta": {"stop_reason": "end_turn"},
            "usage": {"output_tokens": 1},
        },
        {"type": "message_stop"},
    ]
    return "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events)


def _png_data_url() -> str:
    buffer = io.BytesIO()
    Image.new("RGB", (8, 8), "blue").save(buffer, format="PNG")
    return "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()


@pytest.mark.asyncio
async def test_a_breakpoint_on_an_image_message_reaches_anthropic(
    tmp_path: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A screenshot sent after a tool result is the newest message, so the
    rolling breakpoint lands on its image part; the request must still carry it."""

    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path}/cognis.db")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = create_session_factory(engine)
    async with session_factory() as session:
        session.add(
            LLMProvider(
                provider_id="anthropic",
                display_name="Anthropic",
                location="controller",
                backend="litellm",
                config={
                    "preset": "anthropic",
                    "default_model": MODEL,
                    "api_base": "https://api.anthropic.com",
                    "auth_config": {"mode": "secret", "secret_name": "anthropic"},
                },
                status="active",
            )
        )
        await session.commit()
    sent: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, text=_streamed_answer())

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(handler))

    async def native_client(*_args: object, **_kwargs: object):
        async def credential(_reference: str) -> str:
            return "secret"

        return AnthropicMessagesClient(credential, http_client=http_client), (
            "$credential:anthropic-api-key"
        )

    monkeypatch.setattr(LiteLLMProvider, "_native_anthropic_client", native_client)
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": "Stable instructions"},
        {
            "role": "user",
            "content": [
                # A caller-placed breakpoint before an unmarked image stays put.
                {
                    "type": "text",
                    "text": "Open the page and compare it with this.",
                    "cache_control": {"type": "ephemeral", "ttl": "1h"},
                },
                {"type": "image_url", "image_url": {"url": _png_data_url()}},
            ],
        },
        {
            "role": "assistant",
            # An assistant breakpoint belongs on the final block, the tool call.
            "content": [
                {
                    "type": "file",
                    "file": {
                        "filename": "notes.txt",
                        "file_data": "data:text/plain;base64,"
                        + base64.b64encode(b"Example notes.").decode(),
                    },
                    "cache_control": {"type": "ephemeral", "ttl": "1h"},
                }
            ],
            "tool_calls": [
                {
                    "id": "call_1",
                    "type": "function",
                    "function": {"name": "shot", "arguments": "{}"},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "call_1", "content": "Screenshot taken."},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "Screenshot:"},
                {"type": "image_url", "image_url": {"url": _png_data_url()}},
            ],
        },
    ]
    tools = [
        {
            "type": "function",
            "function": {
                "name": "shot",
                "description": "Take a screenshot.",
                "parameters": {"type": "object", "properties": {}},
            },
        }
    ]
    try:
        async for _chunk in LLMService(session_factory, usage_capture=None).stream_generate(
            messages,
            model=MODEL,
            provider_id="anthropic",
            tools=tools,
            cache_breakpoint_index=[{"index": len(messages) - 1, "ttl": "5m"}],
        ):
            pass
    finally:
        await http_client.aclose()
        await engine.dispose()

    markers = [
        (message_index, block["type"], block["cache_control"])
        for message_index, message in enumerate(sent[-1]["messages"])
        for block in message["content"]
        if "cache_control" in block
    ]
    assert markers == [
        (0, "text", {"type": "ephemeral", "ttl": "1h"}),
        (1, "tool_use", {"type": "ephemeral", "ttl": "1h"}),
        (2, "image", {"type": "ephemeral", "ttl": "5m"}),
    ]
    last = sent[-1]["messages"][-1]
    assert [block["type"] for block in last["content"]] == ["tool_result", "text", "image"]
