"""A rules denial nobody could answer reaches the person as one system notice.

The router evaluates through the real Intaris provider (HTTP answered by a
transport stub with Intaris's rules metadata) and stages the notice in a real
inbox. Repeated denials of one rule in one session stay one open notice.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import select

from cognis.core.inbox import InboxItem
from cognis.core.tool_router import ToolRouter
from cognis.models.tool import Permission, ToolCall
from cognis.providers.guardrails.intaris import IntarisProvider
from cognis.runtime_context import RuntimeAccessContext, scoped_runtime_context
from cognis.store.database import create_engine, create_session_factory
from cognis.store.models import InboxNotificationRow, User
from tests.unit.test_tool_router import _agent, _readonly_registry, _session


@pytest_asyncio.fixture
async def inbox(tmp_path) -> AsyncIterator:
    engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'cognis.db'}")
    factory = create_session_factory(engine)
    from cognis.bootstrap import run_schema_bootstrap

    await run_schema_bootstrap(engine)
    async with factory() as db:
        db.add(User(email="user@example.com", name="User", password_hash="x", role="user"))
        await db.commit()
    try:
        yield factory
    finally:
        await engine.dispose()


def _router(factory, answers: list[dict], *, event_bus=None) -> ToolRouter:
    def respond(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/evaluate"
        answer = answers.pop(0)
        return httpx.Response(200, json={"call_id": "e1", "path": "rules", **answer})

    provider = IntarisProvider(
        "http://intaris.test",
        SimpleNamespace(sign_service_jwt=lambda *args, **kwargs: "signed-token"),
    )
    provider.client = httpx.AsyncClient(
        base_url="http://intaris.test", transport=httpx.MockTransport(respond)
    )
    return ToolRouter(
        guardrails=provider,
        non_bypassable_patterns=[],
        session_factory=factory,
        event_bus=event_bus,
    )


def _deny(rule_id: str, *, unattended: bool = True, reason_code: str | None = None) -> dict:
    return {
        "decision": "deny",
        "reasoning": "Denied by rule.",
        "evaluation_metadata": {
            "profile": "rules",
            "rules": {"rule_id": rule_id, "reason_code": reason_code, "unattended": unattended},
        },
    }


async def _evaluate(router: ToolRouter, *, task_id: str | None = "task-7") -> str:
    access = RuntimeAccessContext(
        user_email="user@example.com",
        agent_id="agent-a",
        conversation_id="conv-a",
        task_id=task_id,
    )
    call = ToolCall(call_id="call-1", name="memory_search", arguments={"query": "notes"})
    with scoped_runtime_context(
        user_email="user@example.com", agent_id="agent-a", access_context=access
    ):
        decision = await router.evaluate_tool_call(
            call, _agent({"*": Permission.EVALUATE}), _session(), _readonly_registry()
        )
    return decision.decision


async def _notices(factory) -> list[InboxItem]:
    async with factory() as db:
        rows = (
            await db.scalars(select(InboxNotificationRow).order_by(InboxNotificationRow.created_at))
        ).all()
    return [InboxItem.from_row(row) for row in rows]


@pytest.mark.asyncio
async def test_a_loop_of_unattended_denials_is_one_notice_per_rule(inbox) -> None:
    router = _router(
        inbox,
        [
            _deny("send.outside_recipient"),
            _deny("send.outside_recipient"),
            _deny("send.outside_recipient"),
            _deny("limit.sends", reason_code="runtime_limit"),
        ],
    )

    for _ in range(4):
        assert await _evaluate(router) == "deny"

    first, second = await _notices(inbox)
    assert first.kind == second.kind == "guardrail.denied_unattended"
    assert first.occurrence == 1
    assert first.fix_available
    assert first.href == "/tasks/task-7"
    assert first.subject is not None
    assert first.subject.model_dump(exclude_none=True) == {
        "agent_id": "agent-a",
        "task_id": "task-7",
        "tool_name": "memory_search",
        "rule_id": "send.outside_recipient",
    }
    assert "task task-7" in first.body and "send.outside_recipient" in first.body
    assert second.subject is not None
    assert (second.subject.rule_id, second.subject.code) == ("limit.sends", "runtime_limit")


@pytest.mark.asyncio
async def test_a_chat_denial_names_the_conversation(inbox) -> None:
    router = _router(inbox, [_deny("secrets.read")])

    assert await _evaluate(router, task_id=None) == "deny"

    (notice,) = await _notices(inbox)
    assert notice.href == "/chat/conv-a"
    assert notice.subject is not None
    assert notice.subject.conversation_id == "conv-a"
    assert notice.subject.task_id is None


class _UnavailableDatabase:
    def __call__(self):
        raise ConnectionError("database unavailable")


class _FailingBus:
    async def publish(self, event) -> None:
        raise ConnectionError("event bus unavailable")


@pytest.mark.asyncio
async def test_a_notice_that_cannot_be_stored_leaves_the_denial(inbox) -> None:
    router = _router(_UnavailableDatabase(), [_deny("send.outside_recipient")])

    assert await _evaluate(router) == "deny"


@pytest.mark.asyncio
async def test_a_notice_that_cannot_be_pushed_leaves_the_denial(inbox) -> None:
    router = _router(inbox, [_deny("send.outside_recipient")], event_bus=_FailingBus())

    assert await _evaluate(router) == "deny"
    # Stored all the same; the inbox shows it on the next read.
    (notice,) = await _notices(inbox)
    assert notice.subject is not None
    assert notice.subject.rule_id == "send.outside_recipient"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "answer",
    [
        _deny("send.outside_recipient", unattended=False),
        {"decision": "approve", "evaluation_metadata": {"rules": {"unattended": True}}},
        {"decision": "deny", "reasoning": "Denied."},
    ],
    ids=["attended", "approved", "not-rules"],
)
async def test_other_decisions_raise_no_notice(inbox, answer: dict) -> None:
    router = _router(inbox, [answer])

    await _evaluate(router)

    assert await _notices(inbox) == []
