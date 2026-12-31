"""A Responses conversation moves between two accounts of the same model.

Real turns run through ``AgentLoop``, the context assembler, route recovery and
``LLMService``; every turn starts on a fresh replica. Only Intaris, the tool and
the Codex backend are fakes. The backend rejects encrypted content of another
account like OpenAI does.
"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from cognis.core.agent_loop import AgentLoop
from cognis.core.detached_inference import detached_summary_request
from cognis.ownership import SYSTEM_USER_EMAIL
from cognis.providers.llm.codex import CodexAuth
from cognis.providers.llm.codex_transport import DirectCodexTransport
from cognis.providers.llm.recovery_policy import NamedRouteConfig
from cognis.providers.llm.route_store import InferenceRouteStore
from cognis.providers.llm.service import LLMService
from cognis.store.queries import create_llm_provider
from tests.unit.test_agent_hooks import factory  # noqa: F401
from tests.unit.test_context_projection_run_step import _ReplicaIntaris, _run_replica_turn

MODEL = "gpt-6-luna"


class _CodexBackend:
    """Two accounts; ``limited`` names the one that is out of quota."""

    def __init__(self) -> None:
        self.limited: str | None = None
        self.limit_after_response: str | None = None
        self.answers: list[str | None] = []
        self.served: list[tuple[str, list[dict[str, Any]]]] = []

    def handle(self, request: httpx.Request) -> httpx.Response:
        account = request.headers["ChatGPT-Account-ID"]
        body = json.loads(request.content)
        assert "_cognis" not in json.dumps(body["input"])
        for item in body["input"]:
            secret = item.get("encrypted_content")
            if secret is not None and not secret.startswith(f"{account}:"):
                return httpx.Response(
                    400,
                    json={
                        "error": {
                            "message": "Encrypted content organization_id did not match "
                            "the target organization.",
                            "type": "invalid_request_error",
                            "code": "invalid_encrypted_content",
                        }
                    },
                )
        if account == self.limited:
            return httpx.Response(
                429, json={"error": {"type": "rate_limit_error", "message": "Rate limited."}}
            )
        self.served.append((account, body["input"]))
        self.limited = self.limit_after_response or self.limited
        self.limit_after_response = None
        number = len(self.served)
        text = self.answers.pop(0)
        items: list[dict[str, Any]] = [
            {
                "type": "reasoning",
                "id": f"rs_{number}",
                "summary": [],
                "encrypted_content": f"{account}:{number}",
            }
        ]
        if text is None:
            items.append(
                {
                    "type": "function_call",
                    "id": f"fc_{number}",
                    "call_id": f"call_{number}",
                    "name": "bash",
                    "arguments": json.dumps({"command": f"status {number}"}),
                    "status": "completed",
                }
            )
        else:
            items.append(
                {
                    "type": "message",
                    "id": f"msg_{number}",
                    "role": "assistant",
                    "status": "completed",
                    "content": [{"type": "output_text", "text": text, "annotations": []}],
                }
            )
        events: list[dict[str, Any]] = []
        for index, item in enumerate(items):
            added = {**item, "content": []} if item["type"] == "message" else item
            events.append(
                {"type": "response.output_item.added", "output_index": index, "item": added}
            )
            if item["type"] == "message":
                events.append(
                    {
                        "type": "response.output_text.delta",
                        "output_index": index,
                        "item_id": item["id"],
                        "delta": text,
                    }
                )
            events.append(
                {"type": "response.output_item.done", "output_index": index, "item": item}
            )
        events.append(
            {
                "type": "response.completed",
                "response": {
                    "status": "completed",
                    "output": items,
                    "usage": {"input_tokens": 100, "output_tokens": 5},
                },
            }
        )
        return httpx.Response(
            200, text="".join(f"data: {json.dumps(event)}\n\n" for event in events)
        )


@pytest.fixture
async def codex(factory, monkeypatch, usage_capture):  # noqa: F811
    monkeypatch.setattr("cognis.providers.llm.recovery.compute_delay", lambda *args: 0)
    async with factory() as db:
        for account in ("account-a", "account-b"):
            await create_llm_provider(
                db,
                provider_id=account,
                display_name=account,
                location="controller",
                backend="litellm",
                owner_email=SYSTEM_USER_EMAIL,
                config={
                    "preset": "chatgpt",
                    "codex_transport": "direct",
                    "models": [
                        {
                            "model_id": MODEL,
                            "supports_responses_api": True,
                            "context_window": 300_000,
                            "max_input_tokens": 300_000,
                            "max_output_tokens": 4_096,
                        }
                    ],
                },
            )
        await db.commit()
    await InferenceRouteStore(factory).save(
        NamedRouteConfig(
            name="accounts",
            targets=[
                {"provider_id": "account-a", "model": MODEL, "priority": 0},
                {"provider_id": "account-b", "model": MODEL, "priority": 1},
            ],
            recovery={"max_retries_per_target": 0},
        ),
        owner=SYSTEM_USER_EMAIL,
    )
    backend = _CodexBackend()
    client = httpx.AsyncClient(transport=httpx.MockTransport(backend.handle))

    async def auth(self: Any, row: Any) -> CodexAuth:
        return CodexAuth(access_token="synthetic", account_id=row.provider_id)

    monkeypatch.setattr(LLMService, "_chatgpt_codex_auth", auth)
    monkeypatch.setattr(DirectCodexTransport, "_http_client", lambda self: client)
    intaris = _ReplicaIntaris([])

    async def turn(text: str, *answers: str | None) -> None:
        backend.answers = list(answers)
        service = LLMService(factory, usage_capture=usage_capture)
        try:
            output, _, _ = await _run_replica_turn(
                intaris,
                service,  # type: ignore[arg-type]
                turn_id=f"turn-{text}",
                text=text,
                model="cognis/accounts",
            )
        finally:
            await service.aclose()
        assert output is not None and output.error is None
        assert output.content == answers[-1]

    backend.turn = turn  # type: ignore[attr-defined]
    yield backend
    await client.aclose()


def _transcript(items: list[dict[str, Any]]) -> list[str]:
    """What the model can read, in order; reasoning by the account that wrote it."""

    result: list[str] = []
    for item in items:
        kind = item.get("type")
        if kind == "reasoning":
            result.append(item["encrypted_content"])
        elif kind == "function_call":
            result.append(f"call {item['call_id']} {item['arguments']}")
        elif kind == "function_call_output":
            assert "o" * 200 in str(item["output"])
            result.append(f"result {item['call_id']}")
        elif item.get("role") in {"user", "assistant"}:
            text = item["content"]
            if isinstance(text, list):
                text = "".join(part["text"] for part in text)
            result.append(next((word for word in WORDS if word in text), ""))
    return [entry for entry in result if entry]


WORDS = ("First question", "First answer", "Second question", "Second answer", "Third question")
CALL_1 = 'call call_1 {"command": "status 1"}'
CALL_2 = 'call call_2 {"command": "status 2"}'


@pytest.mark.asyncio
async def test_a_limit_between_turns_moves_the_history_and_returns(codex: Any) -> None:
    await codex.turn("First question", None, "First answer")
    codex.limited = "account-a"
    await codex.turn("Second question", "Second answer")
    codex.limited = "account-b"
    await codex.turn("Third question", "Third answer")

    visible = ["First question", CALL_1, "result call_1", "First answer", "Second question"]
    assert [account for account, _ in codex.served] == [
        "account-a",
        "account-a",
        "account-b",
        "account-a",
    ]
    assert _transcript(codex.served[2][1]) == visible
    # The first account reads its own reasoning again, and not the other one's.
    assert _transcript(codex.served[3][1]) == [
        "First question",
        "account-a:1",
        CALL_1,
        "result call_1",
        "account-a:2",
        "First answer",
        "Second question",
        "Second answer",
        "Third question",
    ]


@pytest.mark.asyncio
async def test_a_limit_inside_a_tool_loop_moves_the_running_turn_and_returns(codex: Any) -> None:
    codex.limit_after_response = "account-a"
    await codex.turn("First question", None, None, "First answer")
    codex.limited = "account-b"
    await codex.turn("Second question", "Second answer")

    assert [account for account, _ in codex.served] == [
        "account-a",
        "account-b",
        "account-b",
        "account-a",
    ]
    assert _transcript(codex.served[1][1]) == ["First question", CALL_1, "result call_1"]
    # Within the turn the second account keeps the reasoning that it wrote itself.
    assert _transcript(codex.served[2][1]) == [
        "First question",
        CALL_1,
        "result call_1",
        "account-b:2",
        CALL_2,
        "result call_2",
    ]
    assert _transcript(codex.served[3][1]) == [
        "First question",
        "account-a:1",
        CALL_1,
        "result call_1",
        CALL_2,
        "result call_2",
        "First answer",
        "Second question",
    ]


@pytest.mark.asyncio
async def test_a_turn_returns_to_the_first_account_inside_its_tool_loop(codex: Any) -> None:
    """The live transcript keeps the reasoning that a request had to leave out."""

    await codex.turn("First question", "First answer")
    codex.limited = "account-a"
    codex.limit_after_response = "account-b"
    await codex.turn("Second question", None, "Second answer")

    assert [account for account, _ in codex.served] == ["account-a", "account-b", "account-a"]
    assert _transcript(codex.served[1][1]) == ["First question", "First answer", "Second question"]
    assert _transcript(codex.served[2][1]) == [
        "First question",
        "account-a:1",
        "First answer",
        "Second question",
        CALL_2,
        "result call_2",
    ]


@pytest.mark.asyncio
async def test_a_detached_summary_moves_to_the_other_account(
    codex: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    summaries: list[str] = []
    run_step = AgentLoop.run_step

    async def run_step_then_summarize(self: AgentLoop, ctx: Any, **kwargs: Any) -> Any:
        output = await run_step(self, ctx, **kwargs)
        codex.limited = "account-a"
        codex.answers = ["Summary"]
        snapshot = await self.session_cache.acquire_context_snapshot(ctx.session)
        request = await detached_summary_request(
            providers=self.providers,
            prepare=lambda: self.prepare_handoff_inference(ctx, snapshot, "Summarize."),
            session=ctx.session,
        )()
        summaries.append(await request.summarize())
        return output

    monkeypatch.setattr(AgentLoop, "run_step", run_step_then_summarize)
    await codex.turn("First question", None, "First answer")

    assert summaries == ["Summary"]
    account, items = codex.served[-1]
    assert account == "account-b"
    assert _transcript(items) == ["First question", CALL_1, "result call_1", "First answer"]


@pytest.mark.asyncio
async def test_a_limit_before_the_first_output_starts_on_the_other_account(codex: Any) -> None:
    codex.limited = "account-a"
    await codex.turn("First question", "First answer")
    codex.limited = "account-b"
    await codex.turn("Second question", "Second answer")

    assert [account for account, _ in codex.served] == ["account-b", "account-a"]
    assert _transcript(codex.served[1][1]) == ["First question", "First answer", "Second question"]
