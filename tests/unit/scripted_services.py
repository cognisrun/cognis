"""A scripted model and an Intaris in memory, for tests of complete applications.

The application, its database, the turn scheduler, the agent loop and the client of Intaris
are real. Only what lies behind the network is replaced.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
from jose import jwt

import cognis.api.app as app_module
from cognis.models.config import ModelInfo, ProviderHealth
from cognis.providers.llm.usage_scope import current_usage_execution

Chunk = dict[str, Any]


# ------------------------------------------------------------------------------- model


def say(text: str, *, finish: str | None = None) -> Chunk:
    """A piece of an answer, and with ``finish`` how the model ended."""
    choice: dict[str, Any] = {"delta": {"content": text}}
    if finish is not None:
        choice["finish_reason"] = finish
    return {"choices": [choice]}


def call(name: str, **arguments: Any) -> Chunk:
    """A call of one tool."""
    function = {"name": name, "arguments": json.dumps(arguments)}
    entry = {"index": 0, "id": f"call-{name}-{time.monotonic_ns()}", "type": "function"}
    return {"choices": [{"delta": {"tool_calls": [{**entry, "function": function}]}}]}


@dataclass(frozen=True)
class ModelRequest:
    """What a turn asked the model."""

    messages: list[dict[str, Any]]
    tools: set[str]
    purpose: str | None
    controller: str

    @property
    def text(self) -> str:
        return json.dumps(self.messages, default=str)

    @property
    def tool_results(self) -> list[str]:
        """The results of this turn's tools, so far."""
        last = max(i for i, m in enumerate(self.messages) if m["role"] == "user")
        return [str(m["content"]) for m in self.messages[last:] if m["role"] == "tool"]


class Model:
    """Answers what a test scripted and remembers every request."""

    def __init__(self) -> None:
        self.requests: list[ModelRequest] = []
        self.info = ModelInfo(model_id="test-model")
        # Returns the chunks, or an async iterator of them.
        self.answer: Callable[[ModelRequest], Any] = lambda request: [say("Here you are.")]

    def about(self, text: str) -> list[ModelRequest]:
        """The requests of turns whose conversation contains this text."""
        return [request for request in self.requests if text in request.text]


class _ModelClient:
    """The model as one controller's LLM provider."""

    def __init__(self, model: Model, controller: str) -> None:
        self._model = model
        self._controller = controller
        self.set_artifact_store = lambda store: None
        self.set_reauthorization_observer = lambda observer: None
        self.set_executor_recovery_notices = lambda dispatcher: None
        self.close = AsyncMock()
        self.aclose = AsyncMock()
        self.clear_inference_limits = AsyncMock(return_value=0)
        self.health = AsyncMock(return_value=ProviderHealth(name="llm", status="healthy"))
        self.resolve_model = AsyncMock(return_value="test-model")
        self.resolve_model_target = AsyncMock(return_value=("test-model", None))

    async def get_model_info(self, *_: Any, **__: Any) -> ModelInfo:
        return self._model.info

    def count_tokens(self, text: str, model: str | None = None) -> int:
        return len(text) // 4

    def count_messages_tokens(self, messages: Any, *_: Any, **__: Any) -> int:
        return len(str(messages)) // 4

    async def generate(self, messages: Any, *, task_type: str, **_: Any) -> dict[str, Any]:
        """Summarize a conversation. Nothing else asks for a whole answer in these tests."""
        if task_type != "compaction":
            raise ValueError(f"no model is configured for {task_type}")
        return {"choices": [{"message": {"content": "They talked about hydrangeas."}}]}

    async def stream_generate(self, messages: Any, **options: Any) -> AsyncIterator[Chunk]:
        binding = current_usage_execution.get()
        request = ModelRequest(
            [dict(message) for message in messages],
            {tool["function"]["name"] for tool in options.get("tools") or []},
            binding.purpose if binding else None,
            self._controller,
        )
        self._model.requests.append(request)
        answer = self._model.answer(request)
        if hasattr(answer, "__aiter__"):
            async for chunk in answer:
                yield chunk
        else:
            for chunk in answer:
                yield chunk


# ---------------------------------------------------------------------------- services


class Intaris:
    """The sessions and events that Intaris keeps, for every controller."""

    def __init__(self) -> None:
        self.sessions: dict[str, dict[str, Any]] = {}
        self.events: dict[str, list[dict[str, Any]]] = {}
        self._appends: dict[tuple[str, str], dict[str, Any]] = {}
        self.now = lambda: "2027-01-01T00:00:00+00:00"
        # While set, reading events fails.
        self.unreadable = False

    def of_type(self, session_id: str, kind: str) -> list[dict[str, Any]]:
        return [event for event in self.events.get(session_id, []) if event["type"] == kind]

    async def answer(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v1/")
        body = json.loads(request.content or b"null")
        if path == "intention":
            session_id = body["session_id"]
            if session_id in self.sessions and body.get("policy") is None:
                return httpx.Response(200, json=self.sessions[session_id])
            user = jwt.get_unverified_claims(request.headers["Authorization"].split()[1])["sub"]
            self.sessions[session_id] = {
                **{"user_id": user, "agent_id": "agent", "status": "active"},
                **{"analytics_enabled": True, "guardrails_enabled": False},
                **{"created_at": "2027-01-01T00:00:00Z", "updated_at": "2027-01-01T00:00:00Z"},
                **self.sessions.get(session_id, {}),
                **{key: value for key, value in body.items() if value is not None},
            }
            self.events.setdefault(session_id, [])
            return httpx.Response(200, json=self._acknowledged(session_id))
        if (found := re.fullmatch(r"session/([^/]+)(/events|/status)?", path)) is None:
            return httpx.Response(200, json={"ok": True, "items": [], "servers": [], "tools": []})
        session_id, rest = found.groups()
        if session_id not in self.sessions:
            return httpx.Response(404, json={"detail": "not found"})
        if rest == "/events":
            if request.method == "POST":
                return httpx.Response(200, json=self._append(session_id, request, body))
            if self.unreadable:
                return httpx.Response(400)
            return httpx.Response(200, json=self._read(session_id, dict(request.url.params)))
        if request.method == "PATCH":
            self.sessions[session_id].update(body)
        return httpx.Response(200, json=self._acknowledged(session_id))

    def _acknowledged(self, session_id: str) -> dict[str, Any]:
        stored = self.sessions[session_id]
        policy = stored.get("policy") or {}
        active = {"version": "hybrid_v1", "profile": policy.get("profile"), **policy}
        return {"ok": True, **stored, "policy": policy, "active_policy": active}

    def _append(self, session_id: str, request: httpx.Request, body: Any) -> dict[str, Any]:
        key = request.url.params.get("idempotency_key")
        if key and (session_id, key) in self._appends:
            return self._appends[session_id, key]
        events = self.events[session_id]
        first = len(events) + 1
        for sent in body:
            events.append({**sent, "seq": len(events) + 1, "ts": sent.get("ts") or self.now()})
        result = {"ok": True, "count": len(body), "first_seq": first, "last_seq": len(events)}
        if key:
            self._appends[session_id, key] = result
        return result

    def _read(self, session_id: str, params: dict[str, str]) -> dict[str, Any]:
        events = list(self.events[session_id])
        last = len(events)
        if "seqs" in params:
            wanted = {int(seq) for seq in params["seqs"].split(",")}
            events = [event for event in events if event["seq"] in wanted]
        if "type" in params:
            events = [event for event in events if event["type"] in params["type"].split(",")]
        limit = int(params.get("limit", 0))
        more = False
        if "before_seq" in params:
            events = [event for event in events if event["seq"] < int(params["before_seq"])]
            more, events = bool(limit) and len(events) > limit, events[-limit:]
        elif "last_n" in params:
            events = events[-int(params["last_n"]) :]
        elif "after_seq" in params:
            events = [event for event in events if event["seq"] > int(params["after_seq"])]
            more, events = bool(limit) and len(events) > limit, events[: limit or None]
        return {"events": events, "last_seq": last, "has_more": more}


class Services:
    """What the applications of a test share."""

    def __init__(self) -> None:
        self.model = Model()
        self.intaris = Intaris()

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Replace what lies behind the network for every application created from now on."""
        for name, value in {
            "COGNIS_DEFAULT_GUARDRAILS_BACKEND": "none",
            "COGNIS_DEFAULT_MEMORY_BACKEND": "none",
            "COGNIS_SERVE_UI": "false",
            "COGNIS_REDIS_URL": "",
        }.items():
            monkeypatch.setenv(name, value)
        build = app_module.build_provider_registry

        def providers(config: Any, *arguments: Any, **options: Any) -> Any:
            registry = build(config, *arguments, **options)
            registry.llm = _ModelClient(self.model, config.controller_id)
            provider = registry.guardrails
            while not hasattr(provider, "client"):
                provider = provider._intaris
            provider.client = httpx.AsyncClient(
                base_url="http://intaris.example.org",
                transport=httpx.MockTransport(self.intaris.answer),
            )
            return registry

        monkeypatch.setattr(app_module, "build_provider_registry", providers)
