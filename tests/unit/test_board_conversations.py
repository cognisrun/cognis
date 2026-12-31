"""Agent work a person starts and controls from a document (a work board row)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from importlib import import_module
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import func, inspect, select, update

from cognis.api.document_chat_work import DocumentChatWork
from cognis.api.routes import deliverables as deliverables_routes
from cognis.api.routes import work_items as work_items_routes
from cognis.core.agent_loop import PauseWaiter
from cognis.core.document_chat import conversation_id_for
from cognis.core.events import Event, EventBus, EventType
from cognis.core.feedback.primitives import FeedbackError
from cognis.core.managed_conversations import ManagedWork
from cognis.core.notifications import NotificationService
from cognis.core.question_sets import normalize_questions
from cognis.core.questions import QuestionOrigin
from cognis.core.rich_work import RichWork
from cognis.core.session import SessionManager
from cognis.core.turn_scheduler import TurnError
from cognis.core.work_items import conversation_work_item
from cognis.models.task import WorkExternal, WorkOrigin
from cognis.store.direct_turns import (
    DirectTurnAdmissionRejected,
    DirectTurnPayloadV1,
    DirectTurnStatus,
    DirectTurnStore,
)
from cognis.store.models import (
    Agent,
    Conversation,
    DirectTurnRequestRow,
    ManagedConversationLink,
    NotificationRow,
)
from cognis.store.project_queries import upsert_project_agent
from cognis.store.queries import (
    create_agent,
    create_conversation,
    create_managed_conversation_link,
    create_project,
    create_project_grant,
    create_user,
)
from tests.unit.test_document_chat import chat, payload, publish  # noqa: F401
from tests.unit.test_feedback_runtime import OTHER, OWNER, harness  # noqa: F401

OUTSIDER = "board-outsider@test.invalid"
WORKER = "board-worker"
KEY = "github:example/repo#88"
ANCHOR = f"work:work_on:{KEY}"
BRIEF = "Work on it: Fix the build\nItem: github github:example/repo#88"


class Turns:
    """The turn scheduler boundary: the real durable admission, no turn runs."""

    def __init__(self, factory: Any) -> None:
        self.factory = factory
        self.store = DirectTurnStore(factory)
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.refuse: TurnError | None = None

    async def submit_turn(self, conversation_id: str, content: str, **kwargs: Any) -> Any:
        self.calls.append((conversation_id, content, kwargs))
        if self.refuse is not None:
            return self.refuse
        async with self.factory() as db:
            agent_id = (await db.get(Conversation, conversation_id)).agent_id
        try:
            await self.store.admit(
                conversation_id=conversation_id,
                session_id=None,
                agent_id=agent_id,
                user_id=kwargs["user_email"],
                idempotency_scope=f"test:{conversation_id}",
                idempotency_key=kwargs["turn_id"],
                payload=DirectTurnPayloadV1(
                    content=content,
                    attachments=[],
                    metadata={"user_message_metadata": kwargs["user_message_metadata"]},
                ).model_dump(mode="json"),
                turn_id=kwargs["turn_id"],
                transaction_participant=kwargs["admission_transaction_participant"],
            )
        except DirectTurnAdmissionRejected:
            return TurnError(
                code="managed_admission_conflict", message="Fence changed.", recoverable=True
            )
        await kwargs["admission_observer"](kwargs["turn_id"], False)
        return None

    def has_active_turn(self, _conversation_id: str) -> bool:
        return False

    def running_turn_state(self, _conversation_id: str) -> None:
        return None

    async def cancel_turn(self, _conversation_id: str) -> bool:
        return False


class Intaris:
    """Session creation and event recording at the Intaris boundary."""

    def __init__(self) -> None:
        self.submit_decision = AsyncMock()

    async def create_session(self, **_kwargs: Any) -> None:
        return None

    async def record_events(self, *_args: Any, **_kwargs: Any) -> Any:
        return SimpleNamespace(ok=True, events=[])

    async def report_reasoning(self, **_kwargs: Any) -> None:
        return None


class Cache:
    """Session cache: the retry path reads the brief back from it."""

    def __init__(self) -> None:
        self.user_messages: list[dict[str, Any]] = []

    async def append_recorded_events(self, *_args: Any) -> None:
        return None

    async def evict(self, _session_id: str) -> None:
        return None

    def get_events_since_compaction(self, _session_id: str, types: Any = None) -> list[Any]:
        return [{"type": "user_message", "data": message} for message in self.user_messages]


@dataclass
class Board:
    h: Any
    work: ManagedWork
    turns: Turns
    notifications: NotificationService
    bus: EventBus
    client: httpx.AsyncClient
    lineage_id: str
    project_id: str

    async def start(self, **overrides: Any) -> Any:
        item, _created = await self.start_created(**overrides)
        return item

    async def start_created(self, **overrides: Any) -> tuple[Any, bool]:
        return await self.work.start_from_board(
            **{
                "owner_email": OWNER,
                "document_lineage_id": self.lineage_id,
                "project_id": self.project_id,
                "target_agent_id": WORKER,
                "origin": WorkOrigin(type="app", id="pcfg_board", anchor=ANCHOR),
                "external": WorkExternal(
                    system="github", key=KEY, url="https://example.org/88", title="Fix the build"
                ),
                "title": "Work on it: Fix the build",
                "brief": BRIEF,
                **overrides,
            }
        )

    async def link(self, item_id: str) -> ManagedConversationLink:
        async with self.h.factory() as db:
            row = await db.get(ManagedConversationLink, item_id.removeprefix("conv:"))
        assert row is not None
        return row

    async def finish(self, item_id: str, turn_state: str = "completed") -> None:
        """End the agent's turn the way the scheduler settles it."""
        async with self.h.factory() as db:
            link = await db.get(ManagedConversationLink, item_id.removeprefix("conv:"))
            link.turn_state, link.active_turn_id = turn_state, None
            link.last_error = "Model unavailable" if turn_state == "failed" else None
            await db.execute(
                update(DirectTurnRequestRow)
                .where(DirectTurnRequestRow.conversation_id == link.target_conversation_id)
                .values(status=DirectTurnStatus.COMPLETED.value)
            )
            await db.commit()


@pytest_asyncio.fixture
async def board(chat):  # noqa: F811
    h, document_chat, _ = chat
    async with h.factory() as db:
        await create_user(db, OUTSIDER, "Outsider", "!")
        await create_agent(db, agent_id=WORKER, owner_email=OWNER, name="Worker", status="active")
        project = await create_project(db, owner_email=OWNER, name="Board")
        await upsert_project_agent(
            db, project_id=project.project_id, agent_id=h.agent_id, added_by=OWNER, is_default=True
        )
        await create_project_grant(
            db,
            project_id=project.project_id,
            granted_by=OWNER,
            grantee_user_email=OTHER,
            permission="member",
        )
        await db.commit()
    body = payload()
    body["blocks"].append(
        {
            "type": "data_table",
            "id": "needs_you",
            "layout": "items",
            "row_key": "key",
            "columns": [{"key": key, "label": key} for key in ("title", "system", "url")],
            "rows": [
                {
                    "key": KEY,
                    "title": "Fix the build",
                    "system": "github",
                    "url": "https://example.org/88",
                }
            ],
            "item": {
                "title_column": "title",
                "work": {
                    "verbs": [
                        {"id": "work_on", "label": "Work on it", "mode": "conversation"},
                        {
                            "id": "request",
                            "label": "Something else…",
                            "mode": "conversation",
                            "request": True,
                            "actions": ["add_bag"],
                        },
                    ],
                    "agents": [WORKER],
                    "context": {"system_column": "system", "url_column": "url"},
                },
            },
        }
    )
    row = await publish(h, body, project_id=project.project_id)
    turns, intaris, cache, bus = Turns(h.factory), Intaris(), Cache(), EventBus()
    providers = SimpleNamespace(guardrails=intaris)
    sessions = SessionManager(h.factory, providers, cache)
    work = ManagedWork(
        session_factory=h.factory,
        session_manager=sessions,
        turn_scheduler=turns,
        document_chat=document_chat,
        guardrails=intaris,
        session_cache=cache,
    )
    notifications = NotificationService(h.factory, PauseWaiter(), bus, providers)
    app = h.app()
    app.include_router(work_items_routes.router)
    app.include_router(deliverables_routes.router)
    app.state.rich_work = RichWork(actions=document_chat.actions, conversations=work)
    app.state.managed_work = work
    app.state.notification_service = notifications
    app.state.turn_scheduler = turns
    app.state.session_cache = cache
    app.state.providers = providers
    document_chat.configure_work(DocumentChatWork(app))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://board.test"
    ) as client:
        yield Board(h, work, turns, notifications, bus, client, row.lineage_id, project.project_id)


def _as(email: str) -> dict[str, str]:
    return {"x-test-user": email}


@pytest.mark.asyncio
async def test_start_creates_one_board_controlled_conversation_per_open_anchor(board) -> None:
    async with board.h.factory() as db:
        agent = await db.get(Agent, WORKER)
        agent.execution = {"auto_profile_selection": {"enabled": True}}
        await db.commit()
    item = await board.start()

    assert (item.kind, item.state, item.project_id, item.agent_id) == (
        "conversation",
        "running",
        board.project_id,
        WORKER,
    )
    assert (item.origin.type, item.origin.id, item.origin.anchor) == ("app", "pcfg_board", ANCHOR)
    assert (item.external.key, item.external.title) == (KEY, "Fix the build")
    # The agent is at work: it can be cancelled, not written to.
    assert "cancel" in item.actions and "send" not in item.actions
    link = await board.link(item.id)
    async with board.h.factory() as db:
        target = await db.get(Conversation, link.target_conversation_id)
    # The owner's own document chat is the controller of record; nothing is notified.
    assert link.controller_conversation_id == conversation_id_for(
        board.lineage_id, f"user:{OWNER}", board.h.agent_id, surface="owner"
    )
    assert (link.controller_session_id, link.notify_on_completion, link.depth) == (None, False, 1)
    assert (target.project_id, target.agent_id, target.context_type) == (
        board.project_id,
        WORKER,
        "agent_work",
    )
    # As in a new chat, the first turn picks the profile when the agent's Auto is on.
    assert target.context_data["initial_agent_profile_selection"]["status"] == "pending"
    [(conversation_id, content, kwargs)] = board.turns.calls
    assert (conversation_id, content) == (target.conversation_id, BRIEF)
    assert kwargs["user_email"] == OWNER
    assert kwargs["user_message_metadata"]["source"] == "work_board"

    listed = await board.client.get(
        "/api/v1/work-items",
        headers=_as(OWNER),
        params={"origin_type": "app", "origin_id": "pcfg_board", "origin_anchor": ANCHOR},
    )
    assert [entry["id"] for entry in listed.json()["items"]] == [item.id]
    from_chats = await board.client.get(
        "/api/v1/work-items", headers=_as(OWNER), params={"origin_type": "chat"}
    )
    assert from_chats.json()["items"] == []

    again, created = await board.start_created(brief="A second brief")
    assert (again.id, created) == (item.id, False)
    assert len(board.turns.calls) == 1


@pytest.mark.asyncio
async def test_a_request_carries_the_persons_words_and_never_drops_them(board) -> None:
    async def start(text: str | None, **extra: Any) -> httpx.Response:
        return await board.client.post(
            f"/api/v1/deliverables/{board.lineage_id}/work",
            headers=_as(OWNER),
            json={
                "block_id": "needs_you",
                "key": KEY,
                "verb": "request",
                "text": text,
                "idempotency_key": uuid4().hex,
                **extra,
            },
        )

    for empty in (None, "", "  \n "):
        refused = await start(empty)
        assert (refused.status_code, refused.json()["detail"]["code"]) == (422, "text_required")
    assert board.turns.calls == []

    words = (
        "Reply in the thread that I will look at this next week, and remind me about it then.\n"
        'Keep it short: "next week" is enough.'
    )
    started = await start(words)
    assert started.status_code == 201, started.text
    item = started.json()["work_item"]
    assert item["title"] == (
        "Reply in the thread that I will look at this next week, and remind me about it then. Keep…"
    )
    assert item["origin"]["anchor"] == f"work:request:{KEY}"
    [(_, brief, _)] = board.turns.calls
    # The words stand last and unchanged, after what the item says and how to carry them out.
    assert brief.endswith(f"\nRequest from {OWNER}: {words}")
    lines = brief.splitlines()
    assert lines[:3] == [
        "Request about: Fix the build",
        f"Item: github {KEY}",
        "Link: https://example.org/88",
    ]
    assert "deliverable_action_run" in brief
    assert "add_bag [" in brief and "grams (" in brief
    assert f'This item\'s key is "{KEY}"' in brief

    # The open conversation would swallow a second request: it is refused, not lost.
    second = await start("Close it")
    assert (second.status_code, second.json()["detail"]["code"]) == (409, "work_open")
    assert len(board.turns.calls) == 1


@pytest.mark.asyncio
async def test_a_conversation_verb_on_a_row_starts_board_work_once(board) -> None:
    async def start() -> httpx.Response:
        return await board.client.post(
            f"/api/v1/deliverables/{board.lineage_id}/work",
            headers=_as(OWNER),
            json={
                "block_id": "needs_you",
                "key": KEY,
                "verb": "work_on",
                "text": "Check CI first",
                "idempotency_key": uuid4().hex,
            },
        )

    first = await start()
    assert first.status_code == 201, first.text
    item = first.json()["work_item"]
    assert (item["kind"], item["agent_id"], item["origin"]["anchor"]) == (
        "conversation",
        WORKER,
        f"work:work_on:{KEY}",
    )
    assert (item["external"]["key"], item["external"]["url"]) == (KEY, "https://example.org/88")
    [(_, brief, _)] = board.turns.calls
    assert brief.startswith("Work on it: Fix the build") and "Check CI first" in brief

    again = await start()
    assert (again.status_code, again.json()["created"]) == (200, False)
    assert again.json()["work_item"]["id"] == item["id"]
    assert len(board.turns.calls) == 1


@pytest.mark.asyncio
async def test_concurrent_starts_of_one_row_make_one_conversation(board) -> None:
    (first, first_created), (second, second_created) = await asyncio.gather(
        board.start_created(), board.start_created()
    )

    assert first.id == second.id
    assert sorted([first_created, second_created]) == [False, True]
    async with board.h.factory() as db:
        open_links = await db.scalar(
            select(func.count())
            .select_from(ManagedConversationLink)
            .where(ManagedConversationLink.conversation_state == "open")
        )
    assert open_links == 1
    assert [content for _, content, _ in board.turns.calls] == [BRIEF]


@pytest.mark.asyncio
async def test_only_the_document_owner_starts_with_a_usable_agent_in_its_project(board) -> None:
    with pytest.raises(FeedbackError) as not_owner:
        await board.start(owner_email=OTHER)
    assert not_owner.value.status == 403
    with pytest.raises(FeedbackError) as elsewhere:
        await board.start(project_id=None)
    assert (elsewhere.value.status, elsewhere.value.code) == (409, "project_mismatch")
    async with board.h.factory() as db:
        await create_agent(db, agent_id="foreign", owner_email=OUTSIDER, name="F", status="active")
        await db.commit()
    with pytest.raises(FeedbackError) as foreign:
        await board.start(target_agent_id="foreign")
    assert foreign.value.status == 422
    assert board.turns.calls == []


@pytest.mark.asyncio
async def test_a_start_whose_brief_is_refused_leaves_nothing_behind(board) -> None:
    board.turns.refuse = TurnError(code="rate_limited", message="Slow down.", recoverable=True)
    with pytest.raises(FeedbackError) as refused:
        await board.start()
    assert refused.value.status == 429
    listed = await board.client.get("/api/v1/work-items", headers=_as(OWNER))
    assert listed.json()["items"] == []

    board.turns.refuse = None
    item = await board.start()
    assert (item.state, len(board.turns.calls)) == ("running", 2)


@pytest.mark.asyncio
async def test_questions_and_approvals_wait_on_the_item_not_the_controller_chat(board) -> None:
    item = await board.start()
    link = await board.link(item.id)
    published: list[Event] = []

    async def record(event: Event) -> None:
        published.append(event)

    board.bus.subscribe(EventType.FOLLOW_UP_TURN_REQUESTED, record)
    question = await board.notifications.create_question(
        origin=QuestionOrigin(
            conversation_id=link.target_conversation_id,
            session_id=link.target_session_id,
            agent_id=WORKER,
            tool_call_id="call-question",
            tool_name="request_user_input",
        ),
        user_email=OWNER,
        notification_id="input_board",
        payload={
            "questions": normalize_questions(
                [
                    {
                        "id": "branch",
                        "question": "Which branch?",
                        "options": [{"id": "main", "label": "main"}],
                    }
                ]
            )
        },
        deliver=False,
    )
    await board.notifications.activate_question("input_board")
    assert (question.notification_type, question.conversation_id) == (
        "step_question",
        link.target_conversation_id,
    )
    waiting = (await board.client.get(f"/api/v1/work-items/{item.id}", headers=_as(OWNER))).json()
    assert (waiting["state"], waiting["waiting"]["kind"]) == ("waiting_for_you", "question")
    assert "answer" in waiting["actions"]
    resolution = asyncio.create_task(
        board.notifications.wait_for_resolution("input_board", timeout=10)
    )
    answered = await board.client.post(
        f"/api/v1/work-items/{item.id}/answer", headers=_as(OWNER), json={"option": "main"}
    )
    assert answered.status_code == 200, answered.text
    resolved = await asyncio.wait_for(resolution, timeout=10)
    assert resolved.decision == "continue"
    assert resolved.data["answers"][0]["selected_option_ids"] == ["main"]

    escalation = await board.notifications.create(
        notification_type="escalation",
        user_email=OWNER,
        conversation_id=link.target_conversation_id,
        session_id=link.target_session_id,
        notification_id="call-board-bash",
        payload={"call_id": "call-board-bash", "tool_name": "bash"},
    )
    assert escalation.conversation_id == link.target_conversation_id
    approved = await board.client.post(f"/api/v1/work-items/{item.id}/approve", headers=_as(OWNER))
    assert approved.status_code == 200, approved.text
    async with board.h.factory() as db:
        row = await db.get(NotificationRow, "call-board-bash")
    assert row.status == "resolved"
    board.notifications._providers.guardrails.submit_decision.assert_awaited()
    assert published == []


@pytest.mark.asyncio
async def test_a_chat_controlled_question_still_goes_to_its_controller_chat(board) -> None:
    async with board.h.factory() as db:
        controller = await create_conversation(db, OWNER, board.h.agent_id, "web")
        target = await create_conversation(db, OWNER, WORKER, "agent_work")
        await create_managed_conversation_link(
            db,
            user_email=OWNER,
            controller_agent_id=board.h.agent_id,
            controller_conversation_id=controller.conversation_id,
            controller_session_id=None,
            target_agent_id=WORKER,
            target_conversation_id=target.conversation_id,
            target_session_id="session-chat-target",
            title="From a chat",
        )
        await db.commit()
    question = await board.notifications.create_question(
        origin=QuestionOrigin(
            conversation_id=target.conversation_id,
            session_id="session-chat-target",
            agent_id=WORKER,
            tool_call_id="call-chat",
            tool_name="request_user_input",
        ),
        user_email=OWNER,
        notification_id="input_chat",
        payload={"questions": normalize_questions([{"id": "q", "question": "Which?"}])},
        deliver=False,
    )
    assert (question.notification_type, question.conversation_id) == (
        "agent_question",
        controller.conversation_id,
    )


@pytest.mark.asyncio
async def test_send_is_for_the_owner_of_open_board_work_only(board) -> None:
    item = await board.start()
    link = await board.link(item.id)
    await board.finish(item.id)

    url = f"/api/v1/work-items/{item.id}/send"
    member = await board.client.post(url, headers=_as(OTHER), json={"text": "Mine now"})
    assert member.status_code == 403, member.text
    outsider = await board.client.post(url, headers=_as(OUTSIDER), json={"text": "Hi"})
    assert outsider.status_code == 404, outsider.text
    sent = await board.client.post(url, headers=_as(OWNER), json={"text": "Also check CI"})
    assert sent.status_code == 202, sent.text
    assert sent.json()["state"] == "running"
    conversation_id, content, kwargs = board.turns.calls[-1]
    assert (conversation_id, content) == (link.target_conversation_id, "Also check CI")
    assert kwargs["user_message_metadata"]["source"] == "work_board"
    stored = await board.link(item.id)
    assert (stored.turn_state, stored.notify_on_completion) == ("running", False)
    busy = await board.client.post(url, headers=_as(OWNER), json={"text": "And more"})
    assert (busy.status_code, busy.json()["detail"]["code"]) == (409, "active_turn_running")
    assert len(board.turns.calls) == 2

    # Two sends that both read the idle link admit one turn between them.
    await board.finish(item.id)
    racing = await asyncio.gather(
        board.client.post(url, headers=_as(OWNER), json={"text": "One"}),
        board.client.post(url, headers=_as(OWNER), json={"text": "Two"}),
    )
    assert sorted(response.status_code for response in racing) == [202, 409]
    # A send that read the link before it was closed does not reopen it.
    await board.finish(item.id)
    stale = await board.link(item.id)
    async with board.h.factory() as db:
        row = await db.get(ManagedConversationLink, stale.link_id)
        row.conversation_state = "closed"
        await db.commit()
    with pytest.raises(FeedbackError):
        await board.work.submit(stale, user_email=OWNER, text="Late")
    assert (await board.link(item.id)).conversation_state == "closed"

    async with board.h.factory() as db:
        controller = await create_conversation(db, OWNER, board.h.agent_id, "web")
        target = await create_conversation(db, OWNER, WORKER, "agent_work")
        chat_link = await create_managed_conversation_link(
            db,
            user_email=OWNER,
            controller_agent_id=board.h.agent_id,
            controller_conversation_id=controller.conversation_id,
            controller_session_id=None,
            target_agent_id=WORKER,
            target_conversation_id=target.conversation_id,
            target_session_id="session-chat-target",
            title="From a chat",
        )
        await db.commit()
    chat_item = conversation_work_item(chat_link, controllable=True)
    assert "send" not in chat_item.actions
    refused = await board.client.post(
        f"/api/v1/work-items/conv:{chat_link.link_id}/send", headers=_as(OWNER), json={"text": "x"}
    )
    assert (refused.status_code, refused.json()["detail"]["code"]) == (409, "chat_controlled")


@pytest.mark.asyncio
async def test_retry_and_cancel_keep_working_for_board_work(board) -> None:
    item = await board.start()
    link = await board.link(item.id)
    await board.finish(item.id, "failed")
    board.work._session_cache.user_messages = [{"content": BRIEF}]

    failed = (await board.client.get(f"/api/v1/work-items/{item.id}", headers=_as(OWNER))).json()
    assert failed["state"] == "failed"
    retried = await board.client.post(f"/api/v1/work-items/{item.id}/retry", headers=_as(OWNER))
    assert retried.status_code == 200, retried.text
    assert retried.json()["state"] == "running"
    assert board.turns.calls[-1][:2] == (link.target_conversation_id, BRIEF)

    cancelled = await board.client.post(f"/api/v1/work-items/{item.id}/cancel", headers=_as(OWNER))
    assert cancelled.status_code == 200, cancelled.text
    assert (cancelled.json()["state"], cancelled.json()["actions"]) == ("cancelled", ["open"])
    closed = await board.client.post(
        f"/api/v1/work-items/{item.id}/send", headers=_as(OWNER), json={"text": "Still there?"}
    )
    assert closed.status_code == 409
    # A start after the cancel is new work.
    assert (await board.start()).id != item.id


@pytest.mark.asyncio
async def test_origin_columns_bootstrap_and_migrate_with_existing_links(board, monkeypatch) -> None:
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    from cognis.bootstrap import _ensure_managed_link_origin_columns

    async with board.h.factory() as db:
        controller = await create_conversation(db, OWNER, board.h.agent_id, "web")
        target = await create_conversation(db, OWNER, WORKER, "agent_work")
        existing = await create_managed_conversation_link(
            db,
            user_email=OWNER,
            controller_agent_id=board.h.agent_id,
            controller_conversation_id=controller.conversation_id,
            controller_session_id="session-controller",
            target_agent_id=WORKER,
            target_conversation_id=target.conversation_id,
            target_session_id="session-target",
            title="Before origins",
        )
        await db.commit()
    migration = import_module("cognis.store.migrations.versions.228_managed_link_origin")
    columns = {"origin_type", "origin_id", "origin_anchor"}

    def shape(sync: Any) -> tuple[set[str], bool]:
        found = inspect(sync)
        names = {c["name"] for c in found.get_columns("managed_conversation_links")}
        indexes = {i["name"] for i in found.get_indexes("managed_conversation_links")}
        return names & columns, "ix_managed_conversation_links_owner_origin" in indexes

    async with board.h.engine.begin() as connection:

        def roundtrip(sync: Any) -> None:
            monkeypatch.setattr(migration, "op", Operations(MigrationContext.configure(sync)))
            assert shape(sync) == (columns, True)
            migration.downgrade()
            assert shape(sync) == (set(), False)
            _ensure_managed_link_origin_columns(sync)
            _ensure_managed_link_origin_columns(sync)
            assert shape(sync) == (columns, True)
            migration.downgrade()
            migration.upgrade()
            migration.upgrade()
            assert shape(sync) == (columns, True)

        await connection.run_sync(roundtrip)
    async with board.h.factory() as db:
        row = await db.scalar(
            select(ManagedConversationLink).where(
                ManagedConversationLink.link_id == existing.link_id
            )
        )
    assert (row.origin_type, row.origin_id, row.origin_anchor) == (None, None, None)
    item = conversation_work_item(row, controllable=True)
    assert (item.origin.type, item.origin.id) == ("chat", controller.conversation_id)
