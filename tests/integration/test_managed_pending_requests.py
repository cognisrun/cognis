"""Credential and sign-in requests raised in managed work reach the controller and the person."""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from cognis.api.attention_actions import (
    list_attention_rows_by_conversation,
    project_attention_summary,
)
from cognis.core.agent_loop import PauseWaiter
from cognis.core.events import Event, EventBus, EventType
from cognis.core.follow_up_currency import FollowUpCurrencyRegistry
from cognis.core.followups import (
    FollowUpOriginKind,
    OtherFollowUp,
    parse_follow_up_metadata,
    render_follow_up_block,
)
from cognis.core.notification_resolution import resolve_credential_notification
from cognis.core.notifications import Notification, NotificationService, PreparedResolution
from cognis.core.turn_scheduler import TurnScheduler
from cognis.store.models import Agent, Base, Conversation, ManagedConversationLink, User
from cognis.store.models import Session as SessionRow

OWNER = "pending-owner@example.com"

# conversation -> (agent, session)
_CONVERSATIONS = {
    "lead": ("lead-agent", "lead-session"),
    "worker": ("worker-agent", "worker-session"),
    "sub": ("sub-agent", "sub-session"),
    "contact": ("contact-agent", "contact-session"),
    "contact-work": ("worker-agent", "contact-work-session"),
    "direct": ("lead-agent", "direct-session"),
}
# link -> (controller conversation, target conversation, kind)
_LINKS = {
    "link-worker": ("lead", "worker", "agent"),
    "link-sub": ("worker", "sub", "agent"),
    "link-contact": ("lead", "contact", "channel"),
    "link-contact-work": ("contact", "contact-work", "agent"),
}


@pytest.fixture(params=["sqlite", "postgres"])
async def pending_service(
    request: pytest.FixtureRequest,
) -> AsyncIterator[tuple[NotificationService, list[Event], Any]]:
    admin = None
    schema = None
    if request.param == "postgres":
        url = os.environ.get("COGNIS_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("COGNIS_TEST_POSTGRES_URL is not configured")
        url = url.replace("postgresql://", "postgresql+asyncpg://", 1)
        schema = f"managed_pending_{uuid.uuid4().hex}"
        admin = create_async_engine(url)
        async with admin.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        engine = create_async_engine(url, connect_args={"server_settings": {"search_path": schema}})
    else:
        engine = create_async_engine("sqlite+aiosqlite://")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as db:
        db.add(User(email=OWNER))
        await db.flush()
        db.add_all(
            Agent(agent_id=agent_id, owner_email=OWNER, name=agent_id)
            for agent_id in sorted({agent for agent, _ in _CONVERSATIONS.values()})
        )
        await db.flush()
        db.add_all(
            Conversation(
                conversation_id=conversation_id,
                user_email=OWNER,
                agent_id=agent_id,
                context_type="web" if conversation_id in {"lead", "direct"} else "agent_work",
                active_session_id=session_id,
            )
            for conversation_id, (agent_id, session_id) in _CONVERSATIONS.items()
        )
        await db.flush()
        db.add_all(
            SessionRow(
                session_id=session_id,
                conversation_id=conversation_id,
                user_email=OWNER,
                agent_id=agent_id,
            )
            for conversation_id, (agent_id, session_id) in _CONVERSATIONS.items()
        )
        await db.flush()
        db.add_all(
            ManagedConversationLink(
                link_id=link_id,
                user_email=OWNER,
                controller_agent_id=_CONVERSATIONS[controller][0],
                controller_conversation_id=controller,
                controller_session_id=_CONVERSATIONS[controller][1],
                target_agent_id=_CONVERSATIONS[target][0],
                target_conversation_id=target,
                target_session_id=_CONVERSATIONS[target][1],
                title=f"Work in {target}",
                kind=kind,
            )
            for link_id, (controller, target, kind) in _LINKS.items()
        )
        await db.commit()
    bus = EventBus()
    follow_ups: list[Event] = []

    async def capture(event: Event) -> None:
        follow_ups.append(event)

    bus.subscribe(EventType.FOLLOW_UP_TURN_REQUESTED, capture)
    service = NotificationService(factory, PauseWaiter(), bus, SimpleNamespace())
    try:
        yield service, follow_ups, factory
    finally:
        await _settle(service)
        await engine.dispose()
        if admin is not None:
            async with admin.begin() as conn:
                await conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
            await admin.dispose()


async def _settle(service: NotificationService) -> None:
    while service._background_tasks:
        await asyncio.gather(*list(service._background_tasks))


async def _request(
    service: NotificationService,
    conversation_id: str,
    *,
    notification_type: str = "credential_request",
) -> Notification:
    """Raise a request the way the agent loop does for request_credential/request_auth_challenge."""
    agent_id, session_id = _CONVERSATIONS[conversation_id]
    credential = notification_type == "credential_request"
    notification = await service.create(
        notification_type=notification_type,
        user_email=OWNER,
        conversation_id=conversation_id,
        task_id=None,
        step_name="direct",
        session_id=session_id,
        notification_id=f"auth_{uuid.uuid4().hex[:12]}",
        payload={
            "credential_id": "forum-login" if credential else None,
            "kind": "username_password" if credential else "otp_code",
            "scope": "user",
            "agent_id": None,
            "origin_agent_id": agent_id,
            "label": "Forum login" if credential else "Forum one-time code",
            "message": "Sign in to the forum to read the thread.",
            "metadata": {"domain": "forum.example.org"},
            "required_fields": ["username", "password"] if credential else ["code"],
            "origin_call_id": "call-request",
            "origin_tool_name": "request_credential" if credential else "request_auth_challenge",
            "expires_at": (datetime.now(UTC) + timedelta(minutes=10)).isoformat(),
        },
    )
    await _settle(service)
    return notification


def _notices(events: list[Event]) -> list[tuple[str, OtherFollowUp, Any]]:
    """The notices sent, as every controller replica parses them."""
    notices = []
    for event in events:
        follow_up = parse_follow_up_metadata(event.data["follow_up"])
        assert isinstance(follow_up, OtherFollowUp)
        notices.append(
            (event.data["conversation_id"], follow_up, event.data.get("origin_session_id"))
        )
    return notices


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("notification_type", "kind"),
    [("credential_request", "username_password"), ("auth_challenge", "otp_code")],
)
async def test_a_managed_request_reaches_the_person_and_the_controller_agent(
    pending_service: Any, notification_type: str, kind: str
) -> None:
    service, follow_ups, factory = pending_service

    request = await _request(service, "worker", notification_type=notification_type)

    # The person answers it in the controller chat and sees it in their attention list.
    assert [
        item.notification_id for item in await service.list_pending(OWNER, conversation_id="lead")
    ] == [request.notification_id]
    async with factory() as db:
        rows = await list_attention_rows_by_conversation(
            db, owner_email=OWNER, conversation_ids=["lead"]
        )
    summary = project_attention_summary(rows["lead"][0], can_mutate=True)
    assert (summary.action_id, summary.kind, summary.availability) == (
        request.notification_id,
        notification_type,
        "actionable",
    )
    assert summary.source.managed_origin_conversation_id == "worker"

    # The agent that started the work is told, so its joined wait yields.
    [(conversation_id, notice, origin_session_id)] = _notices(follow_ups)
    assert (conversation_id, origin_session_id) == ("lead", "lead-session")
    assert notice.metadata == {
        "pending_request_id": request.notification_id,
        "request_type": notification_type,
        "request_kind": kind,
        "credential_id": "forum-login" if notification_type == "credential_request" else None,
        "link_id": "link-worker",
        "target_agent_id": "worker-agent",
        "target_conversation_id": "worker",
        "shown_to_user_in": "lead",
    }
    block = render_follow_up_block(notice)
    assert request.notification_id in block
    assert "Only the user can answer it" in block
    assert await service.pending_request_follow_up_is_current("lead", notice)

    # The agent cannot answer it the way it answers a question.
    with pytest.raises(ValueError, match="not assigned"):
        await service.answer_question(
            request.notification_id,
            user_email=OWNER,
            conversation_id="lead",
            expected_revision=1,
            answers=[{"question_id": "username", "custom_answer": "forum-user"}],
        )
    assert not await service.forward_question(
        request.notification_id, user_email=OWNER, conversation_id="lead", expected_revision=1
    )
    assert (await service.get(request.notification_id)).status == "pending"


@pytest.mark.asyncio
async def test_a_request_the_person_answered_no_longer_wakes_the_controller(
    pending_service: Any,
) -> None:
    service, follow_ups, _ = pending_service
    request = await _request(service, "worker")
    [(_, notice, _)] = _notices(follow_ups)
    waiting = asyncio.create_task(service.wait_for_resolution(request.notification_id, timeout=5))

    assert await resolve_credential_notification(
        service=service,
        notification=request,
        decision="deny",
        user_email=OWNER,
        credentials_provider=None,
    )

    assert (await waiting).decision == "deny"
    assert not await service.pending_request_follow_up_is_current("lead", notice)


@pytest.mark.asyncio
async def test_a_notice_stays_current_through_an_approval_that_fails(
    pending_service: Any,
) -> None:
    """An approval whose write fails releases its claim; its notice must not be lost meanwhile."""
    service, follow_ups, _ = pending_service
    request = await _request(service, "worker")
    [(_, notice, _)] = _notices(follow_ups)
    claimed = asyncio.Event()
    release = asyncio.Event()

    async def failing_write() -> PreparedResolution:
        claimed.set()
        await release.wait()
        raise ValueError("Credential approval is missing required fields: password")

    approval = asyncio.create_task(
        service.resolve(
            request.notification_id,
            "approve",
            {},
            user_email=OWNER,
            prepare_resolution=failing_write,
        )
    )
    await asyncio.wait_for(claimed.wait(), timeout=5)
    assert (await service.get(request.notification_id)).status == "resolving"
    assert await service.pending_request_follow_up_is_current("lead", notice)
    release.set()
    with pytest.raises(ValueError, match="missing required fields"):
        await approval

    assert (await service.get(request.notification_id)).status == "pending"
    assert await service.pending_request_follow_up_is_current("lead", notice)


@pytest.mark.asyncio
async def test_the_controller_chat_admits_the_notice_until_the_request_is_answered(
    pending_service: Any,
) -> None:
    """Real follow-up admission: scope, currency and durable fence; the turn itself is stubbed."""
    service, follow_ups, factory = pending_service
    currency = FollowUpCurrencyRegistry()
    currency.register(FollowUpOriginKind.OTHER, service.pending_request_follow_up_is_current)
    stub = SimpleNamespace()
    scheduler = TurnScheduler(
        session_factory=factory,
        workflow_engine=stub,
        decision_engine=stub,
        task_queue=stub,
        session_manager=stub,
        session_cache=stub,
        compaction_strategy=stub,
        agent_loop=stub,
        pause_waiter=PauseWaiter(),
        notification_service=service,
        providers=stub,
        artifact_store=stub,
        workflow_registry=stub,
        event_bus=service._event_bus,
        follow_up_currency=currency,
    )
    scheduler.submit_turn = AsyncMock(return_value=None)  # type: ignore[method-assign]

    request = await _request(service, "worker")

    scheduler.submit_turn.assert_awaited_once()
    (conversation_id, content), submitted = scheduler.submit_turn.await_args
    assert (conversation_id, content) == ("lead", "")
    assert submitted["user_email"] == OWNER
    assert submitted["system_initiated"] is True
    # Queued behind a running controller turn, a follow-up wakes its joined wait.
    assert submitted["allow_queue"] is True
    [(_, notice, _)] = _notices(follow_ups)
    assert submitted["follow_up"] == notice

    assert await resolve_credential_notification(
        service=service,
        notification=request,
        decision="cancel",
        user_email=OWNER,
        credentials_provider=None,
    )
    stale = notice.model_copy(update={"follow_up_id": "fup_pending_replay"})
    rejected = await scheduler.request_follow_up_turn("lead", stale)
    assert rejected is not None and rejected.code == "stale_follow_up"
    scheduler.submit_turn.assert_awaited_once()


@pytest.mark.asyncio
async def test_a_nested_request_is_shown_at_the_root_and_reported_to_its_own_controller(
    pending_service: Any,
) -> None:
    service, follow_ups, _ = pending_service

    request = await _request(service, "sub")

    assert request.conversation_id == "lead"
    assert request.payload["managed_origin_conversation_id"] == "sub"
    [(conversation_id, notice, origin_session_id)] = _notices(follow_ups)
    assert (conversation_id, origin_session_id) == ("worker", "worker-session")
    assert (notice.metadata["link_id"], notice.metadata["shown_to_user_in"]) == (
        "link-sub",
        "lead",
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("origin", ["contact", "contact-work"])
async def test_a_managed_channel_never_relays_a_request_to_its_recipients(
    pending_service: Any, origin: str
) -> None:
    """The channel's outside people never get the request; the owner's side does."""
    service, follow_ups, _ = pending_service

    request = await _request(service, origin)

    assert request.conversation_id == "lead"
    [(conversation_id, notice, origin_session_id)] = _notices(follow_ups)
    assert (conversation_id, origin_session_id) == ("lead", "lead-session")
    assert notice.metadata["target_conversation_id"] == origin
    assert [
        item.notification_id for item in await service.list_pending(OWNER, conversation_id="lead")
    ] == [request.notification_id]


@pytest.mark.asyncio
async def test_a_managed_tool_approval_wakes_the_controller_agent_too(
    pending_service: Any,
) -> None:
    """A guardrail escalation in managed work is reported like a credential request."""
    service, follow_ups, _ = pending_service
    _, session_id = _CONVERSATIONS["worker"]

    # Raised the way the agent loop raises a guardrail escalation.
    escalation = await service.create(
        notification_type="escalation",
        user_email=OWNER,
        conversation_id="worker",
        task_id=None,
        session_id=session_id,
        notification_id="call_escalation_worker",
        payload={
            "call_id": "call_escalation_worker",
            "tool_call_id": "call-tool",
            "tool_name": "bash",
            "arguments_display": {"command": "rm -rf build/cache"},
            "risk": "high",
            "reasoning": "The command deletes files.",
            "timeout_seconds": 300,
            "context": {"call_id": "call_escalation_worker", "tool_name": "bash"},
        },
    )
    await _settle(service)

    assert escalation.conversation_id == "lead"
    [(conversation_id, notice, origin_session_id)] = _notices(follow_ups)
    assert (conversation_id, origin_session_id) == ("lead", "lead-session")
    assert notice.metadata == {
        "pending_request_id": "call_escalation_worker",
        "request_type": "escalation",
        "request_kind": "bash",
        "credential_id": None,
        "link_id": "link-worker",
        "target_agent_id": "worker-agent",
        "target_conversation_id": "worker",
        "shown_to_user_in": "lead",
    }
    # The person reviews the call on the approval card; the agent learns only the tool.
    block = render_follow_up_block(notice)
    assert "tool approval request" in block
    assert "rm -rf" not in block and "deletes files" not in block
    assert await service.pending_request_follow_up_is_current("lead", notice)

    await service.resolve_timeout("call_escalation_worker")
    assert (await service.get("call_escalation_worker")).status == "resolved"
    assert not await service.pending_request_follow_up_is_current("lead", notice)


@pytest.mark.asyncio
async def test_a_request_in_the_persons_own_chat_needs_no_notice(pending_service: Any) -> None:
    service, follow_ups, _ = pending_service

    request = await _request(service, "direct")

    assert request.conversation_id == "direct"
    assert follow_ups == []
