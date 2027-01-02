"""A credential request raised in managed agent work is answered from the controller side.

Reproduces the 25 Dec 2026 failure: a worker in a managed conversation asked for a
credential, nobody on the controller side heard of it and the request timed out.
The worker runs a real agent loop turn; the person acts only on what the controller
chat shows, the way its credential card resolves a request.
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from cognis.core.agent_loop import (
    CHAT_POLICY,
    CONTROLLER_TOOL_SURFACE_DIRECT_CHAT,
    AgentLoop,
    PauseWaiter,
    SessionLock,
    StepContext,
    StepInterrupted,
)
from cognis.core.events import Event, EventBus, EventType
from cognis.core.followups import OtherFollowUp, parse_follow_up_metadata
from cognis.core.notification_resolution import resolve_credential_notification
from cognis.core.notifications import NotificationService
from cognis.models.agent import AgentDefinition, AgentPermissions
from cognis.models.workflow import StepDefinition
from cognis.providers.credentials.encrypted_db import EncryptedDBCredentialsProvider
from cognis.providers.memory.backends import MemoryBackends
from cognis.store.models import Base, NotificationRow
from cognis.store.queries import (
    create_agent,
    create_conversation,
    create_managed_conversation_link,
    create_session,
    create_user,
    get_agent,
)
from tests.unit.test_agent_loop import (
    _DelegatedForbiddenToolThenTextLLM,
    _FakeContextAssembler,
    _NoopEventBus,
    _NoopGuardrails,
    _NoopRememberQueue,
    _NoopSessionCache,
    _NoopSessionManager,
)

_OWNER = "owner@example.com"
_SECRET = "s3cret-forum-pass-8c1f2e"
_REQUEST = {
    "credential_id": "forum-login",
    "kind": "username_password",
    "label": "Forum login",
    "description": "Sign in to the forum to read the thread.",
    "required_fields": ["username", "password"],
    "metadata": {"domain": "forum.example.org"},
}


async def _worker_requests_a_credential(
    tmp_path: Path,
    *,
    person: str | None,
    timeout_seconds: int = 10,
) -> dict[str, Any]:
    """Run the worker's turn; ``person`` approves or denies what the controller chat shows."""

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'managed.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    key_path = tmp_path / "credential-key"
    key_path.write_bytes(base64.urlsafe_b64encode(os.urandom(32)))
    credentials = EncryptedDBCredentialsProvider(factory, str(key_path))
    async with factory() as db:
        await create_user(db, _OWNER, _OWNER, "test-hash")
        await create_agent(db, agent_id="lead-agent", owner_email=_OWNER, name="Lead")
        await create_agent(
            db, agent_id="worker-agent", owner_email=_OWNER, name="Worker", permissions={}
        )
        await create_conversation(db, _OWNER, "lead-agent", "web", conversation_id="conv-lead")
        await create_session(db, "conv-lead", _OWNER, "lead-agent", session_id="session-lead")
        conversation = await create_conversation(
            db, _OWNER, "worker-agent", "agent_work", conversation_id="conv-worker"
        )
        session = await create_session(
            db, "conv-worker", _OWNER, "worker-agent", session_id="session-worker"
        )
        await create_managed_conversation_link(
            db,
            link_id="mconv_worker",
            user_email=_OWNER,
            controller_agent_id="lead-agent",
            controller_conversation_id="conv-lead",
            controller_session_id="session-lead",
            target_agent_id="worker-agent",
            target_conversation_id="conv-worker",
            target_session_id="session-worker",
            title="Read the forum thread",
            turn_state="running",
        )
        await db.commit()

    bus = EventBus()
    service = NotificationService(factory, PauseWaiter(), bus, SimpleNamespace())
    seen: list[Event] = []
    answers: list[asyncio.Task[bool]] = []

    async def record(event: Event) -> None:
        seen.append(event)

    async def answer(event: Event) -> None:
        # The controller chat lists the request; its credential card resolves it.
        if person is None or event.data.get("conversation_id") != "conv-lead":
            return
        [shown] = await service.list_pending(_OWNER, conversation_id="conv-lead")
        answers.append(
            asyncio.create_task(
                resolve_credential_notification(
                    service=service,
                    notification=shown,
                    decision=person,
                    user_email=_OWNER,
                    credentials_provider=credentials,
                    response_payload=(
                        {"username": "forum-user", "password": _SECRET}
                        if person == "approve"
                        else None
                    ),
                )
            )
        )

    bus.subscribe_all(record)
    bus.subscribe(EventType.FOLLOW_UP_TURN_REQUESTED, answer)

    llm = _DelegatedForbiddenToolThenTextLLM(
        "request_credential", {**_REQUEST, "timeout_seconds": timeout_seconds}
    )
    agent_loop = AgentLoop(
        providers=SimpleNamespace(
            memory=MemoryBackends({}),
            llm=llm,
            guardrails=_NoopGuardrails(),
            credentials=credentials,
        ),
        session_manager=_NoopSessionManager(session_factory=factory),
        session_cache=_NoopSessionCache(),
        context_assembler=_FakeContextAssembler(),
        compaction_strategy=SimpleNamespace(),
        tool_router=SimpleNamespace(),
        remember_queue=_NoopRememberQueue(),
        event_bus=_NoopEventBus(),
        session_lock=SessionLock(),
        pause_waiter=PauseWaiter(),
    )
    agent_loop.notification_service = service
    ctx = StepContext(
        step_definition=StepDefinition(
            name="direct", type="run", prompt="Read the thread.", require_deliverable=False
        ),
        session=session,
        conversation=conversation,
        agent=AgentDefinition(
            agent_id="worker-agent",
            owner_email=_OWNER,
            name="Worker",
            permissions=AgentPermissions(allowed_credentials=[]),
        ),
        policy=CHAT_POLICY,
        user_message="Read the thread.",
        interaction_mode="step_requests",
        controller_tool_surface=CONTROLLER_TOOL_SURFACE_DIRECT_CHAT,
        runtime_info={"executor_owner_email": _OWNER},
    )
    outcome: dict[str, Any] = {"events": seen, "credentials": credentials, "llm": llm}
    try:
        try:
            outcome["output"] = await agent_loop.run_step(ctx)
        except StepInterrupted as exc:
            outcome["interrupted"] = exc
        outcome["answers"] = [await task for task in answers]
        while service._background_tasks:
            await asyncio.gather(*list(service._background_tasks))
        async with factory() as db:
            outcome["notifications"] = list((await db.scalars(select(NotificationRow))).all())
            agent = await get_agent(db, "worker-agent")
            outcome["allowed"] = list((agent.permissions or {}).get("allowed_credentials") or [])
        outcome["stored"] = await credentials.get_credential("forum-login", _OWNER)
    finally:
        await engine.dispose()
    if len(llm.calls) > 1:
        tool_message = next(message for message in llm.calls[1] if message.get("role") == "tool")
        content = str(tool_message["content"])
        outcome["tool_content"] = content
        outcome["tool_result"] = json.loads(content[content.index("{") : content.rindex("}") + 1])
    return outcome


def _notices(events: list[Event]) -> list[OtherFollowUp]:
    notices = []
    for event in events:
        if event.type is EventType.FOLLOW_UP_TURN_REQUESTED:
            follow_up = parse_follow_up_metadata(event.data["follow_up"])
            assert isinstance(follow_up, OtherFollowUp)
            assert event.data["conversation_id"] == "conv-lead"
            notices.append(follow_up)
    return notices


@pytest.mark.asyncio
async def test_the_person_answers_a_managed_workers_credential_request_from_the_controller_chat(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)

    outcome = await _worker_requests_a_credential(tmp_path, person="approve")

    assert outcome["answers"] == [True]
    result = outcome["tool_result"]
    assert result["credential_id"] == "forum-login"
    assert result["credential_kind"] == "username_password"
    assert result["credential_usable_by_agent"] is True
    assert outcome["allowed"] == ["forum-login"]
    stored = outcome["stored"]
    assert stored is not None and stored.kind == "username_password"
    [request] = outcome["notifications"]
    assert (request.conversation_id, request.status) == ("conv-lead", "resolved")
    assert request.payload["managed_origin_conversation_id"] == "conv-worker"
    [notice] = _notices(outcome["events"])
    assert notice.metadata["pending_request_id"] == request.notification_id
    assert notice.metadata["credential_id"] == "forum-login"

    # The value reached only the store: no event, request, notice, log line or model input has it.
    assert _SECRET not in repr([(event.type, event.data) for event in outcome["events"]])
    assert _SECRET not in repr((request.payload, request.resolution))
    assert _SECRET not in caplog.text
    assert _SECRET not in json.dumps(outcome["llm"].calls, default=str)


@pytest.mark.asyncio
async def test_a_denied_managed_credential_request_cancels_the_workers_call(
    tmp_path: Path,
) -> None:
    outcome = await _worker_requests_a_credential(tmp_path, person="deny")

    assert outcome["answers"] == [True]
    assert str(outcome["interrupted"]) == "Authentication request cancelled"
    assert outcome["stored"] is None
    assert outcome["allowed"] == []
    [request] = outcome["notifications"]
    assert request.status == "resolved" and request.resolution["decision"] == "deny"


@pytest.mark.asyncio
async def test_an_unanswered_managed_credential_request_still_times_out(tmp_path: Path) -> None:
    outcome = await _worker_requests_a_credential(tmp_path, person=None, timeout_seconds=1)

    assert outcome["tool_result"] == {"error": "Authentication request timed out."}
    assert outcome["stored"] is None
    [request] = outcome["notifications"]
    assert request.status == "resolved"
    assert request.resolution["reason"] == "timeout"
    assert len(_notices(outcome["events"])) == 1
