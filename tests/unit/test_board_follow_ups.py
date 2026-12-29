"""Follow-ups on board work whose turns the real turn scheduler runs and settles."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import func, select, update

from cognis.core.agent_loop import PauseWaiter
from cognis.core.controller_runtime import ControllerRuntime
from cognis.core.events import EventBus
from cognis.core.turn_scheduler import TurnScheduler
from cognis.core.work_finish_hooks import board_work_results
from cognis.models.workflow import StepOutput
from cognis.store.models import DirectTurnRequestRow, ManagedConversationLink
from cognis.store.queries import (
    admit_managed_conversation_turn,
    create_conversation,
    create_managed_conversation_link,
    lock_open_origin_link,
    mark_managed_conversation_turn_running,
    settle_managed_conversation_link,
)
from tests.unit.test_board_conversations import (
    BRIEF,
    KEY,
    OUTSIDER,
    WORKER,
    _as,
    board,  # noqa: F401
)
from tests.unit.test_document_chat import chat  # noqa: F401
from tests.unit.test_feedback_runtime import OTHER, OWNER, harness  # noqa: F401


class Live:
    """A board whose turns run in the real scheduler; only the model is scripted."""

    def __init__(self, board: Any) -> None:  # noqa: F811
        self.board = board
        self.heard: list[str] = []
        self.hold: asyncio.Event | None = None
        self.fail_next = False
        cache = SimpleNamespace(
            get_entry=Mock(return_value=SimpleNamespace(initialized=True, last_event_seq=0)),
            get_context_usage=Mock(return_value=None),
        )
        controller = ControllerRuntime("controller", incarnation_id="one", schema_compatible=True)
        controller.mark_ready()
        self.scheduler = TurnScheduler(
            session_factory=board.h.factory,
            workflow_engine=SimpleNamespace(run_direct_turn=self.answer),
            decision_engine=SimpleNamespace(decide=AsyncMock(return_value=None)),
            task_queue=SimpleNamespace(),
            session_manager=SimpleNamespace(),
            session_cache=cache,
            compaction_strategy=SimpleNamespace(),
            agent_loop=SimpleNamespace(),
            pause_waiter=PauseWaiter(),
            notification_service=SimpleNamespace(),
            providers=SimpleNamespace(guardrails=SimpleNamespace()),
            artifact_store=board.h.store,
            workflow_registry=SimpleNamespace(),
            event_bus=EventBus(),
            controller_runtime=controller,
        )

    async def answer(self, **_kwargs: Any) -> StepOutput:
        if self.hold is not None:
            await self.hold.wait()
        if self.fail_next:
            self.fail_next = False
            raise RuntimeError("Model unavailable")
        return StepOutput(summary=f"Answer {len(self.heard)}")

    async def start(self, verb: str = "work_on", text: str | None = None) -> Any:
        response = await self.board.client.post(
            f"/api/v1/deliverables/{self.board.lineage_id}/work",
            headers=_as(OWNER),
            json={
                "block_id": "needs_you",
                "key": KEY,
                "verb": verb,
                "text": text,
                "idempotency_key": uuid4().hex,
            },
        )
        return response

    async def send(
        self, item_id: str, text: str, email: str = OWNER, key: str | None = None
    ) -> Any:
        return await self.board.client.post(
            f"/api/v1/work-items/{item_id}/send",
            headers=_as(email),
            json={"text": text, **({"idempotency_key": key} if key else {})},
        )

    async def item(self, item_id: str) -> dict[str, Any]:
        response = await self.board.client.get(f"/api/v1/work-items/{item_id}", headers=_as(OWNER))
        return response.json()

    async def close_idle(self, item_id: str) -> Any:
        """What "Start a new one" sends before it starts the new run."""
        link = await self.board.link(item_id)
        return await self.board.client.post(
            f"/api/v1/conversations/{link.target_conversation_id}/managed/close",
            headers=_as(OWNER),
            json={"only_when_idle": True},
        )

    async def settled(self, item_id: str, state: str = "done") -> dict[str, Any]:
        """Wait until the scheduler itself settled the turn."""
        for _ in range(400):
            link = await self.board.link(item_id)
            async with self.board.h.factory() as db:
                running = await db.scalar(
                    select(func.count())
                    .select_from(DirectTurnRequestRow)
                    .where(
                        DirectTurnRequestRow.conversation_id == link.target_conversation_id,
                        DirectTurnRequestRow.terminal_at.is_(None),
                    )
                )
            if link.active_turn_id is None and link.last_result_turn_id and not running:
                item = await self.item(item_id)
                assert item["state"] == state, item
                return item
            await asyncio.sleep(0.02)
        raise AssertionError(
            f"The turn never settled: {(link.conversation_state, link.turn_state)}"
        )


@pytest_asyncio.fixture
async def live(board, monkeypatch):  # noqa: F811
    from cognis.api.routes import conversations as conversations_routes

    live = Live(board)
    scheduler = live.scheduler

    async def prepared(*, conversation: Any, session: Any, **_kwargs: Any) -> Any:
        return conversation, session, False

    async def append(*, content: str, **_kwargs: Any) -> tuple[bool, int]:
        # The boundary where the person's message enters the transcript.
        live.heard.append(content)
        return True, len(live.heard)

    monkeypatch.setattr(scheduler, "_prepare_idle_checkpoint_turn_cancellation_safe", prepared)
    monkeypatch.setattr(scheduler, "_persist_admitted_user_message", append)
    monkeypatch.setattr(
        scheduler, "_prepare_tool_call_ledger_for_turn", AsyncMock(return_value=None)
    )
    app = board.client._transport.app
    app.include_router(conversations_routes.router)
    app.state.turn_scheduler = scheduler
    board.work._scheduler = scheduler
    await scheduler.start_direct_turn_runtime()
    try:
        yield live
    finally:
        if live.hold is not None:
            live.hold.set()
        await scheduler.stop_direct_turn_runtime()


async def _turn_texts(live: Live, item_id: str) -> list[str]:
    link = await live.board.link(item_id)
    async with live.board.h.factory() as db:
        rows = await db.scalars(
            select(DirectTurnRequestRow)
            .where(DirectTurnRequestRow.conversation_id == link.target_conversation_id)
            .order_by(DirectTurnRequestRow.created_at)
        )
        return [row.payload["content"] for row in rows]


@pytest.mark.asyncio
async def test_a_person_keeps_talking_to_finished_board_work(live) -> None:
    started = await live.start()
    item_id = started.json()["work_item"]["id"]
    first = await live.settled(item_id)
    assert "send" in first["actions"]

    for text in ("What about the tests?", "And the docs?"):
        sent = await live.send(item_id, text)
        assert sent.status_code == 202, sent.text
        answered = await live.settled(item_id)
        assert "send" in answered["actions"]

    texts = await _turn_texts(live, item_id)
    assert texts[0].startswith(BRIEF.splitlines()[0])
    assert texts[1:] == ["What about the tests?", "And the docs?"]
    assert live.heard == texts
    # Every answer is one result for the board's finish hook.
    link = await live.board.link(item_id)
    async with live.board.h.factory() as db:
        # SQLite keeps turn times in whole seconds.
        since = link.created_at - timedelta(seconds=1)
        results = await board_work_results(db, since=since)
    assert [result.state for result in results] == ["done"] * 3
    assert len({result.idempotency_key for result in results}) == 3


@pytest.mark.asyncio
async def test_the_conversation_names_its_work_item_to_its_owner(live) -> None:
    """The payload `ui/e2e/chat-surface-contract.spec.ts` answers with."""
    item_id = (await live.start()).json()["work_item"]["id"]
    await live.settled(item_id)
    link = await live.board.link(item_id)
    detail = await live.board.client.get(
        f"/api/v1/conversations/{link.target_conversation_id}",
        params={"include_state": False},
        headers=_as(OWNER),
    )
    assert detail.status_code == 200, detail.text
    body = detail.json()
    assert body["is_readonly_for_caller"] is False
    assert body["context"]["type"] == "agent_work"
    managed = body["managed_agent"]
    assert (managed["work_item_id"], managed["turn_state"]) == (item_id, "completed")
    assert managed["conversation_state"] != "closed"


@pytest.mark.asyncio
async def test_a_follow_up_waits_for_the_agent_and_one_of_two_wins(live) -> None:
    live.hold = asyncio.Event()
    item_id = (await live.start()).json()["work_item"]["id"]
    busy = await live.send(item_id, "Too early")
    assert (busy.status_code, busy.json()["detail"]["code"]) == (409, "active_turn_running")
    assert "send" not in (await live.item(item_id))["actions"]
    live.hold.set()
    await live.settled(item_id)

    live.hold = asyncio.Event()
    racing = await asyncio.gather(live.send(item_id, "One"), live.send(item_id, "Two"))
    assert sorted(response.status_code for response in racing) == [202, 409]
    live.hold.set()
    await live.settled(item_id)
    texts = await _turn_texts(live, item_id)
    assert len(texts) == 2 and texts[1] in {"One", "Two"}


@pytest.mark.asyncio
async def test_a_follow_up_continues_after_a_failed_turn(live) -> None:
    live.fail_next = True
    item_id = (await live.start()).json()["work_item"]["id"]
    failed = await live.settled(item_id, "failed")
    assert {"send", "retry"} <= set(failed["actions"])
    assert (await live.send(item_id, "Try the other way")).status_code == 202
    await live.settled(item_id)


@pytest.mark.asyncio
async def test_only_the_owner_follows_up_on_finished_work(live) -> None:
    item_id = (await live.start()).json()["work_item"]["id"]
    await live.settled(item_id)
    assert (await live.send(item_id, "Mine now", OTHER)).status_code == 403
    assert (await live.send(item_id, "Hi", OUTSIDER)).status_code == 404
    assert len(await _turn_texts(live, item_id)) == 1


@pytest.mark.asyncio
async def test_closed_board_work_never_reopens(live) -> None:
    item_id = (await live.start()).json()["work_item"]["id"]
    await live.settled(item_id)
    assert (await live.close_idle(item_id)).status_code == 200
    closed = await live.item(item_id)
    assert closed["actions"] == ["open"]
    refused = await live.send(item_id, "Still there?")
    assert (refused.status_code, refused.json()["detail"]["code"]) == (409, "closed")

    # Neither turn admission nor a late turn launch opens it again.
    link = await live.board.link(item_id)
    async with live.board.h.factory() as db:
        assert (
            await admit_managed_conversation_turn(
                db,
                link.link_id,
                turn_id="turn-late",
                turn_state="running",
                notify_on_completion=False,
                control_metadata=None,
            )
            is None
        )
        assert not await mark_managed_conversation_turn_running(
            db,
            link.target_conversation_id,
            turn_id="turn-late",
            target_session_id=link.target_session_id,
        )
        await db.commit()
    assert (await live.board.link(item_id)).conversation_state == "closed"


@pytest.mark.asyncio
async def test_a_row_has_one_usable_run_until_the_person_starts_a_new_one(live) -> None:
    first = (await live.start()).json()["work_item"]["id"]
    await live.settled(first)
    again = await live.start()
    assert (again.status_code, again.json()["work_item"]["id"]) == (200, first)

    # A row may carry several finished runs from before a finished run stayed usable.
    async with live.board.h.factory() as db:
        source = await db.get(ManagedConversationLink, first.removeprefix("conv:"))
        target = await create_conversation(db, OWNER, WORKER, "agent_work")
        from cognis.models.task import work_external_of, work_origin_of

        origin = work_origin_of(source)
        newer = await create_managed_conversation_link(
            db,
            user_email=OWNER,
            controller_agent_id=source.controller_agent_id,
            controller_conversation_id=source.controller_conversation_id,
            controller_session_id=None,
            target_agent_id=WORKER,
            target_conversation_id=target.conversation_id,
            target_session_id=None,
            title="Newer finished run",
            external=work_external_of(source),
            origin=origin,
        )
        newer_id = f"conv:{newer.link_id}"
        await db.execute(
            update(ManagedConversationLink)
            .where(ManagedConversationLink.link_id == newer.link_id)
            .values(conversation_state="completed", turn_state="completed")
        )
        await db.commit()
    async with live.board.h.factory() as db:
        usable = await lock_open_origin_link(db, user_email=OWNER, origin=origin)
    assert usable is not None and f"conv:{usable.link_id}" == newer_id

    assert (await live.close_idle(newer_id)).status_code == 200
    fresh = await live.start()
    assert fresh.status_code == 201, fresh.text
    assert fresh.json()["work_item"]["id"] not in {first, newer_id}


@pytest.mark.asyncio
async def test_start_a_new_one_never_closes_a_run_that_is_working(live) -> None:
    item_id = (await live.start()).json()["work_item"]["id"]
    await live.settled(item_id)
    live.hold = asyncio.Event()
    assert (await live.send(item_id, "One more thing")).status_code == 202
    refused = await live.close_idle(item_id)
    assert (refused.status_code, refused.json()["detail"]["code"]) == (409, "active_turn_running")
    live.hold.set()
    await live.settled(item_id)


@pytest.mark.asyncio
async def test_sending_the_same_message_again_after_a_lost_reply_starts_no_second_turn(
    live,
) -> None:
    item_id = (await live.start()).json()["work_item"]["id"]
    await live.settled(item_id)

    live.hold = asyncio.Event()
    assert (await live.send(item_id, "Post it", key="draft-1")).status_code == 202
    while_working = await live.send(item_id, "Post it", key="draft-1")
    assert while_working.status_code == 202, while_working.text
    live.hold.set()
    await live.settled(item_id)
    after = await live.send(item_id, "Post it", key="draft-1")
    assert (after.status_code, after.json()["state"]) == (202, "done")
    assert (await _turn_texts(live, item_id))[1:] == ["Post it"]

    # A chat mode directive is taken out of the stored message; its repeat is still a repeat.
    for _ in range(2):
        assert (await live.send(item_id, "/plan Post it", key="draft-1")).status_code == 202
        await live.settled(item_id)
    assert (await _turn_texts(live, item_id))[1:] == ["Post it", "Post it"]

    # Two requests at once are one message; a new key makes the same words a new one.
    live.hold = asyncio.Event()
    racing = await asyncio.gather(*(live.send(item_id, "Post it", key="draft-2") for _ in range(2)))
    assert [response.status_code for response in racing] == [202, 202]
    live.hold.set()
    await live.settled(item_id)
    assert (await _turn_texts(live, item_id))[1:] == ["Post it"] * 3

    # Another person cannot learn whether a message was sent.
    assert (await live.send(item_id, "Post it", OTHER, key="draft-1")).status_code == 403


@pytest.mark.asyncio
@pytest.mark.parametrize("on_board", [True, False])
async def test_a_late_result_keeps_closed_board_work_closed(live, on_board) -> None:
    """A close that raced a new turn can leave that turn bound to the closed run."""
    item_id = (await live.start()).json()["work_item"]["id"]
    await live.settled(item_id)
    link = await live.board.link(item_id)
    async with live.board.h.factory() as db:
        await db.execute(
            update(ManagedConversationLink)
            .where(ManagedConversationLink.link_id == link.link_id)
            .values(
                conversation_state="closed",
                turn_state="interrupted",
                active_turn_id="turn-late",
                **({} if on_board else {"origin_type": None}),
            )
        )
        assert await settle_managed_conversation_link(
            db,
            link.link_id,
            expected_active_turn_id="turn-late",
            conversation_state="completed",
            turn_state="completed",
            target_session_id=link.target_session_id,
            last_result_summary="Late answer",
            last_error=None,
            clear_active_turn_id=True,
            clear_notify_on_completion=True,
            completed=True,
        )
        await db.commit()
    settled = await live.board.link(item_id)
    # Work a chat controls keeps its own rule: a settled turn reopens it.
    assert settled.conversation_state == ("closed" if on_board else "completed")
    assert (settled.active_turn_id, settled.last_result_summary) == (None, "Late answer")
    if on_board:
        refused = await live.send(item_id, "Still there?")
        assert refused.json()["detail"]["code"] == "closed"
