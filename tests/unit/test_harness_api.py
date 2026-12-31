"""The ``/v1`` inference API on Claude Code: the real route, host and binary."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Request

from cognis.api.authentication import AuthenticatedUser
from cognis.api.routes.inference import router
from cognis.providers.llm.inference_api import InferenceAPIService
from tests.support.harness_stack import MODEL
from tests.support.scripted_anthropic import ScriptedAnthropic, call, text
from tests.unit.test_agent_hooks import factory  # noqa: F401
from tests.unit.test_harness_chat import (  # noqa: F401
    BACKUP_MODEL,
    World,
    add_ordinary_provider,
    conversation,
    pytestmark,
    world,
)
from tests.unit.test_harness_context_run_step import OWNER

SCHEMA = {
    "type": "object",
    "properties": {"title": {"type": "string"}},
    "required": ["title"],
    "additionalProperties": False,
}
LOOKUP = {
    "type": "function",
    "function": {
        "name": "lookup",
        "description": "Look up a word",
        "parameters": {"type": "object", "properties": {"word": {"type": "string"}}},
    },
}


class Client:
    """A client of the inference API that reads both answer forms alike."""

    def __init__(self, http: httpx.AsyncClient, *, stream: bool) -> None:
        self.http = http
        self.stream = stream

    async def ask(
        self, *messages: dict[str, Any], model: str = f"claude/{MODEL}", **options: Any
    ) -> dict[str, Any]:
        """Return ``{"message", "finish_reason", "usage"}`` or ``{"error"}``."""
        body = {
            "model": model,
            "messages": list(messages) or [{"role": "user", "content": "hi"}],
            "stream": self.stream,
            **options,
        }
        if self.stream:
            body["stream_options"] = {"include_usage": True}
        response = await self.http.post("/v1/chat/completions", json=body)
        if not self.stream:
            answer = response.json()
            if "error" in answer:
                return {"status": response.status_code, "error": answer["error"]}
            assert response.status_code == 200
            return {**answer["choices"][0], "usage": answer["usage"]}
        assert response.status_code == 200
        lines = [line for line in response.text.split("\n\n") if line]
        assert lines.pop() == "data: [DONE]"
        chunks = [json.loads(line.removeprefix("data: ")) for line in lines]
        if "error" in chunks[-1]:
            return {"status": 400, "error": chunks[-1]["error"]}
        message: dict[str, Any] = {"role": "assistant", "content": ""}
        calls: dict[int, dict[str, Any]] = {}
        finish = usage = None
        for chunk in chunks:
            assert set(chunk) <= {"id", "object", "created", "model", "choices", "usage"}
            usage = chunk.get("usage") or usage
            for choice in chunk["choices"]:
                finish = choice.get("finish_reason") or finish
                message["content"] += choice["delta"].get("content") or ""
                for part in choice["delta"].get("tool_calls") or ():
                    known = calls.setdefault(
                        part["index"], {"id": part.get("id"), "function": {"arguments": ""}}
                    )
                    known["function"]["name"] = part["function"].get("name") or known[
                        "function"
                    ].get("name")
                    known["function"]["arguments"] += part["function"].get("arguments") or ""
        if calls:
            message["tool_calls"] = [calls[index] for index in sorted(calls)]
        return {"message": message, "finish_reason": finish, "usage": usage}


@pytest.fixture(params=[False, True], ids=["whole", "streamed"])
async def client(world: World, request: pytest.FixtureRequest) -> AsyncIterator[Client]:  # noqa: F811
    await world.executor()
    app = FastAPI()
    app.state.session_factory = world.factory
    app.state.providers = SimpleNamespace(llm=world.a.llm)
    app.state.inference_api = InferenceAPIService(world.a.llm, world.factory)

    @app.middleware("http")
    async def sign_in(incoming: Request, call_next: Any) -> Any:
        incoming.state.user = AuthenticatedUser(
            email=OWNER, name="Owner", role="user", auth_type="session"
        )
        return await call_next(incoming)

    app.include_router(router)
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://cognis.test") as http:
        yield Client(http, stream=request.param)
    # Each API session stays live on its executor for the next request.
    assert world.stack.executors[0].uploads() == 0


async def test_a_conversation_with_the_tools_of_the_client(
    client: Client,
    world: World,  # noqa: F811
) -> None:
    api = world.api
    api.reply(text("Checking."), call("lookup", {"word": "a"}, "toolu_1"))
    question = {"role": "user", "content": "what is a"}
    system = {"role": "system", "content": "Be brief."}
    first = await client.ask(system, question, tools=[LOOKUP])
    message = first["message"]
    assert (message["content"], first["finish_reason"]) == ("Checking.", "tool_calls")
    (asked,) = message["tool_calls"]
    assert (asked["id"], asked["function"]["name"]) == ("toolu_1", "lookup")
    assert json.loads(asked["function"]["arguments"]) == {"word": "a"}
    assert first["usage"]["completion_tokens"] == 10

    api.reply(text("A letter."))
    message["tool_calls"][0]["type"] = "function"
    second = await client.ask(
        system,
        question,
        message,
        {"role": "tool", "tool_call_id": "toolu_1", "content": "a letter"},
        tools=[LOOKUP],
    )
    assert (second["message"]["content"], second["finish_reason"]) == ("A letter.", "stop")
    before, after = api.requests
    assert conversation(before) == ["user: what is a"]
    lines = conversation(after)
    assert lines[:3] == [
        "user: what is a",
        "assistant: Checking.",
        'call toolu_1: lookup {"word": "a"}',
    ]
    assert "a letter" in lines[3]
    assert "Be brief." in after.system
    assert [tool["name"] for tool in after.body["tools"]] == ["lookup"]


async def test_a_tool_of_the_client_keeps_its_name(
    client: Client,
    world: World,  # noqa: F811
) -> None:
    read = {
        "type": "function",
        "function": {
            "name": "Read",
            "parameters": {"type": "object", "properties": {"file_path": {"type": "string"}}},
        },
    }
    world.api.reply(call("Read", {"file_path": "notes.txt"}, "toolu_r"))
    answer = await client.ask(tools=[read])
    (asked,) = answer["message"]["tool_calls"]
    assert asked["function"]["name"] == "Read"
    assert [tool["name"] for tool in world.api.last.body["tools"]] == ["Read"]


@pytest.mark.parametrize("option", ["max_tokens", "max_completion_tokens"])
async def test_output_limit(client: Client, world: World, option: str) -> None:  # noqa: F811
    await client.ask(**{option: 777})
    assert world.api.last.body["max_tokens"] == 777


@pytest.mark.parametrize("effort", ["low", "high"])
async def test_effort(client: Client, world: World, effort: str) -> None:  # noqa: F811
    await client.ask(reasoning_effort=effort)
    assert world.api.last.body["output_config"]["effort"] == effort


async def test_json_schema(client: Client, world: World) -> None:  # noqa: F811
    world.api.reply(call("StructuredOutput", {"title": "x"}, "toolu_s"))
    answer = await client.ask(
        response_format={"type": "json_schema", "json_schema": {"name": "t", "schema": SCHEMA}}
    )
    assert json.loads(answer["message"]["content"]) == {"title": "x"}
    assert not answer["message"].get("tool_calls")
    assert answer["finish_reason"] == "stop"
    (offered,) = world.api.last.body["tools"]
    assert offered["input_schema"]["properties"] == SCHEMA["properties"]


async def test_json_object(client: Client, world: World) -> None:  # noqa: F811
    world.api.reply(text('{"a": 1}'))
    answer = await client.ask(response_format={"type": "json_object"})
    assert answer["message"]["content"] == '{"a": 1}'
    assert "JSON object" in world.api.last.system


@pytest.mark.parametrize(("choice", "offered"), [("auto", ["lookup"]), ("none", [])])
async def test_tool_choice(
    client: Client,
    world: World,  # noqa: F811
    choice: str,
    offered: list[str],
) -> None:
    await client.ask(tools=[LOOKUP], tool_choice=choice)
    assert [tool["name"] for tool in world.api.last.body.get("tools", [])] == offered


async def test_sampling_options_are_dropped(client: Client, world: World) -> None:  # noqa: F811
    await client.ask()
    plain = world.api.last.body
    options = {"top_p": 0.5, "seed": 7, "presence_penalty": 1, "frequency_penalty": 1}
    answer = await client.ask(temperature=0.2, **options)
    assert answer["message"]["content"] == "ok"
    sent = world.api.last.body
    assert set(options) & set(sent) == set()
    assert sent.get("temperature") == plain.get("temperature")


_UNSUPPORTED: list[tuple[dict[str, Any], str]] = [
    ({"tools": [LOOKUP], "tool_choice": "required"}, "tool_choice"),
    (
        {
            "tools": [LOOKUP],
            "tool_choice": {"type": "function", "function": {"name": "lookup"}},
        },
        "tool_choice",
    ),
    ({"stop": ["END"]}, "stop"),
    ({"tools": [LOOKUP], "parallel_tool_calls": False}, "parallel_tool_calls"),
    ({"response_format": {"type": "xml"}}, "response_format 'xml'"),
]


@pytest.mark.parametrize(("options", "named"), _UNSUPPORTED)
async def test_an_option_that_cannot_be_honoured_is_named(
    client: Client,
    world: World,  # noqa: F811
    options: dict[str, Any],
    named: str,
) -> None:
    answer = await client.ask(**options)
    assert answer["status"] == 400
    assert answer["error"]["code"] == "unsupported_option"
    assert named in answer["error"]["message"]
    assert world.api.requests == []


@pytest.mark.parametrize(
    ("part", "named"),
    [
        ({"type": "input_audio", "input_audio": {"data": "AAAA", "format": "wav"}}, "audio"),
        ({"type": "file", "file": {"file_data": "data:text/plain;base64,YQ=="}}, "file"),
    ],
)
async def test_input_that_cannot_be_read_is_named(
    client: Client,
    world: World,  # noqa: F811
    part: dict[str, Any],
    named: str,
) -> None:
    answer = await client.ask({"role": "user", "content": [part]})
    assert answer["error"]["code"] == "unsupported_option"
    assert named in answer["error"]["message"]
    assert world.api.requests == []


async def test_a_route_skips_a_harness_that_would_reject(
    client: Client,
    world: World,  # noqa: F811
) -> None:
    async with ScriptedAnthropic() as other:
        await add_ordinary_provider(world.stack, other)
        route = await world.stack.route(("claude", MODEL), ("ordinary", BACKUP_MODEL))
        other.reply(text("From the other model."))
        answer = await client.ask(model=route, stop=["END"])
        assert answer["message"]["content"] == "From the other model."
        assert other.last.body["stop_sequences"] == ["END"]
    assert world.api.requests == []
