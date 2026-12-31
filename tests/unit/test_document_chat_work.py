"""The owner's document chat starts and steers agents' work on the document's rows."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import update

from cognis.api.chat_v2.schemas import ToolCallTimelineItem
from cognis.core.document_chat_policy import document_chat_tool_allowed
from cognis.core.document_people import PersonGrantRequest, set_person
from cognis.core.events import Event, EventType
from cognis.core.question_sets import normalize_questions
from cognis.core.questions import QuestionOrigin
from cognis.core.step_profiles import StepProfileRegistry
from cognis.core.turn_scheduler import TurnError, TurnResult
from cognis.core.untrusted_content import unwrap_untrusted_tool_output
from cognis.models.session import ConversationContext
from cognis.models.task import WorkOrigin
from cognis.models.tool import ToolCall
from cognis.store.direct_turns import DirectTurnPayloadV1, DirectTurnStatus
from cognis.store.models import (
    Conversation,
    DeliverableRow,
    DirectTurnRequestRow,
    FollowUpIntentRow,
)
from cognis.store.queries import (
    close_idle_managed_conversation_link,
    get_deliverable_lineage_head,
)
from tests.unit.test_board_conversations import KEY, OUTSIDER, _as, board  # noqa: F401 - fixture
from tests.unit.test_document_chat import (  # noqa: F401 - fixture
    _bound_conversation,
    chat,
    message,
    publish,
    share_headers,
    url,
)
from tests.unit.test_feedback_runtime import OTHER, OWNER, harness  # noqa: F401 - fixture
from tests.unit.test_package_work_board_actions import ledger_file
from tests.unit.test_step_profile_enforcement import _call
from tests.unit.test_turn_scheduler import _managed_test_scheduler
from tests.unit.test_work_board_chat import ScriptedModel, publish_board, run_turn

START = {"operation": "start", "list_id": "needs_you", "key": KEY, "verb": "work_on"}


async def head_of(board: Any) -> DeliverableRow:  # noqa: F811
    async with board.h.factory() as db:
        return await get_deliverable_lineage_head(db, board.lineage_id)


async def call(
    service: Any, conversation_id: str, turn_id: str, tool: str, **arguments: Any
) -> dict[str, Any]:
    result = await service.handle(
        ToolCall(call_id=uuid4().hex, name=tool, arguments=arguments), conversation_id, turn_id
    )
    return {**json.loads(result.output), "refused": result.is_error}


async def follow_up_turn(h: Any, conversation_id: str, follow_up: dict[str, Any]) -> str:
    """Admit the turn a follow-up opens, with the request the scheduler records."""
    turn_id = "turn_" + uuid4().hex[:12]
    async with h.factory() as db:
        conversation = await db.get(Conversation, conversation_id)
    await h.scheduler.store.admit(
        conversation_id=conversation_id,
        session_id=None,
        agent_id=conversation.agent_id,
        user_id=conversation.user_email,
        idempotency_scope=f"direct:{conversation_id}:system",
        idempotency_key=turn_id,
        payload=DirectTurnPayloadV1(
            content="", attachments=[], metadata={"follow_up": follow_up, "system_initiated": True}
        ).model_dump(mode="json"),
        turn_id=turn_id,
    )
    return turn_id


@pytest.mark.asyncio
async def test_the_chat_works_on_a_row_like_its_buttons(board, chat) -> None:  # noqa: F811
    h, service, client = chat
    row = await head_of(board)
    said = "Work on the build. Check CI first, and  also CHECK ci\nlater."
    conversation_id, turn = await _bound_conversation(h, client, row, _as(OWNER), said)

    async def work(**arguments: Any) -> dict[str, Any]:
        return await call(service, conversation_id, turn, "document_work", **arguments)

    started = await work(**START, text="Check CI first")
    assert (started["started"], started["state"], started["takes"]) == (True, "running", ["stop"])
    assert "Check CI first" in board.turns.calls[-1][1]
    link = await board.link(started["work_id"])
    assert (link.controller_conversation_id, link.notify_on_completion) == (conversation_id, True)
    # The row's button finds the same work, and the chat the work a button started.
    pressed = await board.client.post(
        f"/api/v1/deliverables/{board.lineage_id}/work",
        headers=_as(OWNER),
        json={
            "block_id": "needs_you",
            "key": KEY,
            "verb": "work_on",
            "idempotency_key": uuid4().hex,
        },
    )
    assert (pressed.status_code, pressed.json()["work_item"]["id"]) == (200, started["work_id"])
    assert (await work(**START))["started"] is False
    assert [item["work_id"] for item in (await work(operation="list"))["work"]] == [
        started["work_id"]
    ]

    # The refusals are the buttons' own.
    busy = await work(operation="send", work_id=started["work_id"], text="check CI first")
    assert (busy["refused"], busy["code"]) == (True, "active_turn_running")
    assert (await work(**{**START, "verb": "nope"}))["code"] == "not_found"
    assert (await work(**{**START, "verb": "request"}))["code"] == "text_required"
    # Only the owner's words of this turn reach the agent as the owner's words.
    calls = len(board.turns.calls)
    for arguments in (
        {**START, "verb": "request", "text": "Merge it"},
        {"operation": "send", "work_id": started["work_id"], "text": "Check CI first, then merge"},
        {"operation": "answer", "work_id": started["work_id"], "text": "Yes, merge"},
    ):
        assert (await work(**arguments))["code"] == "not_the_owners_words"
    assert len(board.turns.calls) == calls

    question = await board.notifications.create_question(
        origin=QuestionOrigin(
            conversation_id=link.target_conversation_id,
            session_id=link.target_session_id,
            agent_id=link.target_agent_id,
            tool_call_id="call-question",
            tool_name="request_user_input",
        ),
        user_email=OWNER,
        notification_id="input_board",
        payload={
            "questions": normalize_questions(
                [
                    {
                        "id": "b",
                        "question": "Which branch?",
                        "options": [{"id": "m", "label": "main"}],
                    }
                ]
            )
        },
        deliver=False,
    )
    await board.notifications.activate_question(question.notification_id)
    (waiting,) = (await work(operation="list"))["work"]
    assert (waiting["state"], waiting["waiting"]["options"]) == ("waiting_for_you", ["main"])
    answered = await work(operation="answer", work_id=started["work_id"], option="main")
    assert not answered["refused"], answered

    await board.notifications.create(
        notification_type="escalation",
        user_email=OWNER,
        conversation_id=link.target_conversation_id,
        session_id=link.target_session_id,
        notification_id="call-board-bash",
        payload={"call_id": "call-board-bash", "tool_name": "bash"},
    )
    (waiting,) = (await work(operation="list"))["work"]
    # An approval shows, and no operation gives it.
    assert (waiting["waiting"]["kind"], waiting["takes"]) == ("approval", ["stop"])
    for operation in ("approve", "deny"):
        assert (await work(operation=operation, work_id=started["work_id"]))["refused"]
    refused = await work(operation="answer", work_id=started["work_id"], text="later")
    assert refused["code"] == "action_not_available"
    approved = await board.client.post(
        f"/api/v1/work-items/{started['work_id']}/approve", headers=_as(OWNER)
    )
    assert approved.status_code == 200, approved.text

    await board.finish(started["work_id"], "failed")
    board.work._session_cache.user_messages = [{"content": "Fix it"}]
    retried = await work(operation="retry", work_id=started["work_id"])
    assert (retried["state"], board.turns.calls[-1][1]) == ("running", "Fix it")
    assert (await board.link(started["work_id"])).notify_on_completion is True
    await board.finish(started["work_id"])
    sent = await work(operation="send", work_id=started["work_id"], text="also check CI later")
    assert (sent["state"], board.turns.calls[-1][1]) == ("running", "also check CI later")
    stopped = await work(operation="stop", work_id=started["work_id"])
    assert (stopped["state"], stopped["takes"]) == ("cancelled", [])


@pytest.mark.asyncio
async def test_the_chat_continues_finished_work_until_it_is_closed(
    board,  # noqa: F811
    chat,  # noqa: F811
) -> None:
    """The scheduler's own settlement ends each turn; the chat hears every end once."""
    h, service, client = chat
    row = await head_of(board)
    mine, turn = await _bound_conversation(h, client, row, _as(OWNER), "What about the tests?")

    async def work(**arguments: Any) -> dict[str, Any]:
        return await call(service, mine, turn, "document_work", **arguments)

    heard: list[str] = []

    async def record(event: Event) -> None:
        heard.append(event.data["follow_up"]["status"])

    board.bus.subscribe(EventType.FOLLOW_UP_TURN_REQUESTED, record)
    scheduler = _managed_test_scheduler(h.factory, board.bus)

    async def end(work_id: str, error: str | None = None) -> None:
        link = await board.link(work_id)
        ended, session = link.target_conversation_id, link.target_session_id
        if error is not None:
            failure = TurnError(code="failed", message=error, recoverable=False)
            await scheduler._publish_turn_error(
                ended, session, failure, turn_id=link.active_turn_id
            )
        else:
            await scheduler._publish_turn_completed(
                TurnResult(
                    conversation_id=ended,
                    session_id=session,
                    message_id="msg",
                    turn_id=link.active_turn_id,
                    final_content="Done.",
                )
            )
        # The runtime ends the request itself, which this scheduler does not run.
        async with h.factory() as db:
            await db.execute(
                update(DirectTurnRequestRow)
                .where(DirectTurnRequestRow.conversation_id == ended)
                .values(status=DirectTurnStatus.COMPLETED.value)
            )
            await db.commit()

    started = await work(**START)
    assert started["reports_back"] is True
    item = {"work_id": started["work_id"]}
    await end(item["work_id"])
    assert (await board.link(item["work_id"])).conversation_state == "completed"
    finished = await work(operation="list", **item)
    assert (finished["state"], "send" in finished["takes"]) == ("done", True)
    again = await work(**START)
    assert (again["started"], again["work_id"]) == (False, item["work_id"])

    sent = await work(operation="send", text="What about the tests?", **item)
    assert (sent["refused"], sent["state"]) == (False, "running"), sent
    await end(item["work_id"], "Model unavailable")
    failed = await work(operation="list", **item)
    assert (failed["state"], {"send", "retry"} <= set(failed["takes"])) == ("failed", True)
    board.work._session_cache.user_messages = [{"content": "What about the tests?"}]
    retried = await work(operation="retry", **item)
    assert (retried["refused"], retried["state"]) == (False, "running"), retried
    await end(item["work_id"])
    assert heard == ["completed", "failed", "completed"]

    async with h.factory() as db:
        assert await close_idle_managed_conversation_link(
            db, item["work_id"].removeprefix("conv:"), reason="start_new"
        )
        await db.commit()
    calls = len(board.turns.calls)
    closed = await work(operation="list", **item)
    assert (closed["state"], closed["takes"]) == ("cancelled", [])
    refused = await work(operation="send", text="What about the tests?", **item)
    assert (refused["refused"], refused["code"]) == (True, "closed")
    assert (await work(operation="retry", **item))["refused"]
    assert len(board.turns.calls) == calls
    fresh = await work(**START)
    assert fresh["started"] is True and fresh["work_id"] != item["work_id"]


@pytest.mark.asyncio
async def test_the_chat_knows_that_work_a_button_started_does_not_report_to_it(
    board,  # noqa: F811
    chat,  # noqa: F811
) -> None:
    h, service, client = chat
    row = await head_of(board)
    mine, turn = await _bound_conversation(h, client, row, _as(OWNER), "And the docs?")
    pressed = await board.client.post(
        f"/api/v1/deliverables/{board.lineage_id}/work",
        headers=_as(OWNER),
        json={
            "block_id": "needs_you",
            "key": KEY,
            "verb": "work_on",
            "idempotency_key": uuid4().hex,
        },
    )
    work_id = pressed.json()["work_item"]["id"]
    await board.finish(work_id)

    again = await call(service, mine, turn, "document_work", **START)
    assert (again["work_id"], again["started"], again["reports_back"]) == (work_id, False, False)
    sent = await call(
        service,
        mine,
        turn,
        "document_work",
        operation="send",
        work_id=work_id,
        text="And the docs?",
    )
    assert (sent["state"], sent["reports_back"]) == ("running", False), sent
    assert (await board.link(work_id)).notify_on_completion is False


@pytest.mark.asyncio
async def test_an_open_card_shows_its_item_twice_and_both_rows_start_the_same_work(
    board,  # noqa: F811
    chat,  # noqa: F811
    tmp_path: Path,
) -> None:
    """The Work board lists the item of an open card once more, in the card's own list."""
    h, service, client = chat
    path = tmp_path / "work-board.duckdb"
    ledger_file(path, {"Old parser": 30, "New export": 5})
    row, _ = await publish_board(h, path)
    mine, turn = await _bound_conversation(
        h, client, row, _as(OWNER), params={"open_work": "tracker:r#1"}
    )
    read = await call(
        service, mine, turn, "document_read", part="data", page="overview", find="Old parser"
    )
    found = json.loads(read["content"])
    assert found["not_current"] == []
    assert {match["row"]["key"] for match in found["rows"]} == {"tracker:r#1"}
    verbs = {match["list_id"]: match["row"]["verbs"] for match in found["rows"]}
    assert len(verbs) == 2 and "run_item_today" in verbs
    assert all("review" in offered for offered in verbs.values())
    first, second = [
        await call(
            service,
            mine,
            turn,
            "document_work",
            operation="start",
            list_id=list_id,
            key="tracker:r#1",
            verb="review",
        )
        for list_id in verbs
    ]
    assert (first["started"], second["started"]) == (True, False)
    assert first["work_id"] == second["work_id"]


@pytest.mark.asyncio
async def test_only_the_owner_gets_the_work_tool(board, chat) -> None:  # noqa: F811
    """A project member and a link guest may chat and run actions, never work with agents."""
    h, service, client = chat
    row = await head_of(board)
    mine, my_turn = await _bound_conversation(h, client, row, _as(OWNER))
    started = await call(service, mine, my_turn, "document_work", **START)
    calls = len(board.turns.calls)

    readers = [await _bound_conversation(h, client, row, _as(OTHER), surface="project")]
    guest, exchange = await share_headers(h, client, row, allow_actions=True, guest=True)
    sent = await client.post(
        f"/api/v1/public/feedback/chat/messages?deliverable_id={row.deliverable_id}",
        headers=guest,
        json=message(),
    )
    assert sent.status_code == 200, sent.text
    readers.append(
        await guest_turn(h, row, f"guest:{exchange['guest_session']['guest_session_id']}")
    )

    profile = StepProfileRegistry().resolve_reference("system:document-chat", "document chat")
    for conversation_id, _turn in [(mine, my_turn), *readers]:
        async with h.factory() as db:
            conversation = await db.get(Conversation, conversation_id)
        offered = document_chat_tool_allowed(
            tool_name="document_work",
            tool=None,
            context=ConversationContext(type="web", platform_data=conversation.context_data),
            profile=profile,
        )
        assert offered is (conversation_id == mine)
    for conversation_id, turn in readers:
        for arguments in (
            {"operation": "list"},
            START,
            {"operation": "send", "work_id": started["work_id"], "text": "Mine now"},
            {"operation": "answer", "work_id": started["work_id"], "text": "Yes"},
            {"operation": "retry", "work_id": started["work_id"]},
            {"operation": "stop", "work_id": started["work_id"]},
        ):
            refused = await call(service, conversation_id, turn, "document_work", **arguments)
            assert (refused["refused"], refused["code"]) == (True, "not_owner")
    outsider = await client.post(url(row, "/messages"), headers=_as(OUTSIDER), json=message())
    assert outsider.status_code == 404
    assert len(board.turns.calls) == calls


async def guest_turn(h: Any, row: Any, reader_key: str) -> tuple[str, str]:
    from sqlalchemy import select

    from cognis.core.document_chat import conversation_id_for
    from cognis.store.models import DirectTurnRequestRow

    conversation_id = conversation_id_for(row.lineage_id, reader_key, h.agent_id, surface="link")
    async with h.factory() as db:
        turn_id = await db.scalar(
            select(DirectTurnRequestRow.turn_id).where(
                DirectTurnRequestRow.conversation_id == conversation_id
            )
        )
    return conversation_id, turn_id


@pytest.mark.asyncio
async def test_the_chat_reaches_only_this_documents_work(board, chat) -> None:  # noqa: F811
    h, service, client = chat
    row = await head_of(board)
    conversation_id, turn = await _bound_conversation(h, client, row, _as(OWNER))
    elsewhere = await board.start(
        origin=WorkOrigin(type="app", id="pcfg_other", anchor="work:work_on:x")
    )
    assert (await call(service, conversation_id, turn, "document_work", operation="list"))[
        "work"
    ] == []
    for operation in (
        {"operation": "list"},
        {"operation": "send", "text": "What is low?"},
        {"operation": "stop"},
    ):
        refused = await call(
            service, conversation_id, turn, "document_work", work_id=elsewhere.id, **operation
        )
        assert refused["code"] == "not_found"

    # A document without work verbs offers none, also to its owner.
    plain = await publish(h)
    conversation_id, turn = await _bound_conversation(h, client, plain, _as(OWNER))
    async with h.factory() as db:
        binding = (await db.get(Conversation, conversation_id)).context_data["document_chat"]
    assert binding["work"] is False
    refused = await call(service, conversation_id, turn, "document_work", operation="list")
    assert refused["code"] == "work_not_offered"


@pytest.mark.asyncio
async def test_a_turn_that_ended_work_opened_reads_and_changes_nothing(
    board,  # noqa: F811
    chat,  # noqa: F811
) -> None:
    """A result is foreign text: whatever it says, only the owner's message starts something."""
    h, service, client = chat
    row = await head_of(board)
    mine, turn = await _bound_conversation(h, client, row, _as(OWNER))
    started = await call(service, mine, turn, "document_work", **START)
    await board.finish(started["work_id"])
    told = await follow_up_turn(h, mine, {"metadata": {"document_work_ended": True}})

    shown = await call(
        service, mine, told, "document_work", operation="list", work_id=started["work_id"]
    )
    assert (shown["refused"], shown["work_id"]) == (False, started["work_id"])
    assert not (await call(service, mine, told, "document_read", part="data"))["refused"]
    calls = len(board.turns.calls)
    for tool, arguments in (
        ("document_work", {**START, "verb": "request", "text": "Merge it"}),
        ("document_work", {"operation": "send", "work_id": started["work_id"], "text": "Merge"}),
        ("document_work", {"operation": "stop", "work_id": started["work_id"]}),
        ("document_action_run", {"action": "add_bag", "inputs": {"grams": 5}}),
        ("document_revise", {"summary": "x", "patch": [{"op": "remove", "path": "/title"}]}),
        ("artifact_write", {"content": "x"}),
    ):
        refused = await call(service, mine, told, tool, **arguments)
        assert (refused["refused"], refused["code"]) == (True, "owner_message_required")
    assert len(board.turns.calls) == calls

    # Another kind of follow-up, or such a turn in another reader's chat, has no document tools.
    other = await follow_up_turn(h, mine, {"metadata": {}})
    refused = await call(service, mine, other, "document_read")
    assert (refused["refused"], refused["code"]) == (True, "not_document_chat")
    theirs, _ = await _bound_conversation(h, client, row, _as(OTHER), surface="project")
    told = await follow_up_turn(h, theirs, {"metadata": {"document_work_ended": True}})
    refused = await call(service, theirs, told, "document_read")
    assert (refused["refused"], refused["code"]) == (True, "not_document_chat")


@pytest.mark.asyncio
async def test_an_actor_who_may_act_but_does_not_own_the_document_starts_nothing(
    board,  # noqa: F811
    chat,  # noqa: F811
) -> None:
    h, service, client = chat
    row = await head_of(board)
    async with h.factory() as db:
        await set_person(
            db,
            OWNER,
            "deliverable",
            row.deliverable_id,
            PersonGrantRequest(principal_email=OUTSIDER, expected_version=0, allow_actions=True),
        )
        await db.commit()
    conversation_id, turn = await _bound_conversation(h, client, row, _as(OUTSIDER))
    refused = await call(service, conversation_id, turn, "document_work", **START)
    assert (refused["refused"], refused["code"]) == (True, "not_owner")


@pytest.mark.asyncio
async def test_the_three_oldest_reviews_are_done_and_each_result_is_told_once(
    board,  # noqa: F811
    chat,  # noqa: F811
    tmp_path: Path,
) -> None:
    """On the Work board: the chat finds the rows, starts the work, ends its turn, and tells
    each result in the turn it gets when the work ends."""
    h, service, client = chat
    path = tmp_path / "work-board.duckdb"
    ledger_file(path, {"Rotate keys": 2, "Move tokens": 9, "New export": 5, "Old parser": 30})
    row, _ = await publish_board(h, path)
    found: dict[str, Any] = {}

    def read(results: dict[str, Any], call_id: str) -> Any:
        return json.loads(unwrap_untrusted_tool_output(results[call_id]))

    def ask(results: dict[str, Any]) -> Iterator[dict[str, Any]]:
        yield _call(
            "find", "document_read", {"part": "data", "page": "overview", "find": "tracker"}
        )
        rows = json.loads(read(results, "find")["content"])["rows"]
        reviews = [match for match in rows if match["row"].get("v_review")]
        oldest = sorted(
            reviews, key=lambda match: int(match["row"]["seen"].split()[0]), reverse=True
        )[:3]
        for number, match in enumerate(oldest):
            start = {"list_id": match["list_id"], "key": match["row"]["key"], "verb": "review"}
            yield _call(f"start-{number}", "document_work", {"operation": "start", **start})
            found[match["row"]["item_title"]] = read(results, f"start-{number}")

    model = ScriptedModel(ask)
    await run_turn(h, service, client, row, model)
    assert "document_work" in model.tool_names[0]
    assert list(found) == ["Old parser", "Move tokens", "New export"]
    assert all(started["started"] for started in found.values()), found

    follow_ups: list[dict[str, Any]] = []

    async def record(event: Event) -> None:
        follow_ups.append(event.data)

    board.bus.subscribe(EventType.FOLLOW_UP_TURN_REQUESTED, record)
    scheduler = _managed_test_scheduler(h.factory, board.bus)
    told: dict[str, str] = {}
    for title, started in found.items():
        link = await board.link(started["work_id"])
        ended = TurnResult(
            conversation_id=link.target_conversation_id,
            session_id=link.target_session_id,
            message_id="msg",
            turn_id=link.active_turn_id,
            final_content=f"Reviewed {title}: two findings.",
        )
        follow_ups.clear()
        await scheduler._publish_turn_completed(ended)
        await scheduler._publish_turn_completed(ended)
        (event,) = follow_ups
        assert event["conversation_id"] == link.controller_conversation_id
        # The notice names the work by its ID; its title and result are read as tool data.
        assert started["work_id"] in event["follow_up"]["description"]
        assert "two findings" not in json.dumps(event) and title not in json.dumps(event)
        # An open panel waits for the answer that is on its way.
        assert (await client.get(url(row), headers=_as(OWNER))).json()["pending"] is True

        def tell(
            results: dict[str, Any], title: str = title, started: dict[str, Any] = started
        ) -> Iterator[dict[str, Any]]:
            yield _call(
                "read", "document_work", {"operation": "list", "work_id": started["work_id"]}
            )
            told[title] = read(results, "read")["result"]

        turn_id = await follow_up_turn(h, event["conversation_id"], event["follow_up"])
        async with h.factory() as db:
            await db.execute(update(FollowUpIntentRow).values(status="submitted"))
            await db.commit()
        await run_turn(h, service, client, row, ScriptedModel(tell), turn_id=turn_id)
    assert told == {title: f"Reviewed {title}: two findings." for title in found}


def test_the_reader_sees_what_the_chat_did_not_what_it_looked_up() -> None:
    from cognis.api.document_chat_timeline import reader_item
    from cognis.api.document_chat_transcript import project_items

    def item(operation: str) -> ToolCallTimelineItem:
        return ToolCallTimelineItem(
            id=f"call:{operation}",
            sort_key="1",
            source_refs=[],
            stable=True,
            call_id=operation,
            tool_name="document_work",
            status="complete",
            arguments={"operation": operation, "verb": "review", "text": "private words"},
            result_preview=json.dumps({"label": "Review: Move tokens"}),
        )

    looked, started = item("list"), item("start")
    assert reader_item(looked) is None
    assert reader_item(started).arguments == {"operation": "start", "verb": "review"}
    assert [(shown.label, shown.status) for shown in project_items([looked, started])] == [
        ("Review: Move tokens", "completed")
    ]
