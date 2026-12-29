"""Work items: state mapping, access, live updates and the link migration."""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime, timedelta
from importlib import import_module
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import insert, inspect, schema, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from cognis.core.work_items import (
    WorkItemFilters,
    conversation_work_item,
    list_work_items,
    task_work_item,
)
from cognis.models.task import WorkExternal
from cognis.store.database import create_session_factory
from cognis.store.models import (
    Base,
    Conversation,
    ManagedConversationLink,
    NotificationRow,
    Task,
    User,
)
from cognis.store.queries import (
    create_agent,
    create_conversation,
    create_managed_conversation_link,
    create_task,
    create_user,
)
from cognis.store.work_live_invalidation import (
    read_live_work_revision,
    register_live_work_waker,
)
from tests.unit.test_api_stage7 import _auth_headers, _create_test_client

OWNER = "owner@example.com"
OTHER = "other@example.com"
TOOL_LINE = "Tool 'data_sql' completed."
NOW = datetime(2026, 6, 1, 12, 0, tzinfo=UTC)


def _task(status: str, *, pause: str | None = None, **values: Any) -> Task:
    state = {"pending_pause_type": pause} if pause else {}
    if pause == "gate":
        state["pending_pause_payload"] = {
            "message": "Ship it?",
            "options": [
                {"label": "Ship", "action": "continue"},
                {"label": "Stop", "action": "cancel"},
            ],
        }
    return Task(
        task_id="t1",
        title="Review",
        agent_id="agent-1",
        created_by=OWNER,
        status=status,
        workflow_state=state,
        updated_at=NOW,
        **values,
    )


def _notice(kind: str, **payload: Any) -> NotificationRow:
    return NotificationRow(
        notification_id=f"n-{kind}",
        notification_type=kind,
        user_email=OWNER,
        status="pending",
        payload=payload,
        created_at=NOW,
    )


def _link(conversation: str, turn: str, **values: Any) -> ManagedConversationLink:
    return ManagedConversationLink(
        link_id="mconv_1",
        user_email=OWNER,
        controller_conversation_id="conv-controller",
        target_conversation_id="conv-child",
        target_agent_id="agent-2",
        title="Research",
        conversation_state=conversation,
        turn_state=turn,
        updated_at=NOW,
        **{"kind": "agent", **values},
    )


@pytest.mark.parametrize(
    "task,pending,state,waiting,actions",
    [
        (_task("queued"), [], "queued", None, ["open", "cancel"]),
        (_task("ready"), [], "queued", None, ["open", "cancel"]),
        (_task("running"), [], "running", None, ["open", "cancel"]),
        (
            _task("paused", pause="gate"),
            [],
            "waiting_for_you",
            ("gate", ["continue", "cancel"]),
            ["open", "approve", "deny", "cancel"],
        ),
        (
            _task("paused", pause="step_input"),
            [_notice("step_question", questions=[{"question": "Which repo?"}])],
            "waiting_for_you",
            ("question", []),
            ["open", "answer", "cancel"],
        ),
        (
            _task("paused", pause="agent_question"),
            # Its agent answers; the owner may, but nothing waits for them.
            [_notice("agent_question", questions=[{"question": "Which branch?"}])],
            "paused",
            ("question", []),
            ["open", "answer", "cancel"],
        ),
        (
            _task("paused", pause="credential_request"),
            [],
            "waiting_for_you",
            ("credential", []),
            ["open", "cancel"],
        ),
        (
            _task("paused", pause="auth_challenge"),
            [],
            "waiting_for_you",
            ("credential", []),
            ["open", "cancel"],
        ),
        (
            # A pending Intaris escalation in the task's session.
            _task("running"),
            [_notice("escalation", tool_name="bash")],
            "waiting_for_you",
            ("approval", ["approve", "deny"]),
            ["open", "approve", "deny", "cancel"],
        ),
        (
            # Owner pause or blocked recovery: nothing for a person to answer.
            _task("paused"),
            [],
            "paused",
            None,
            ["open", "cancel"],
        ),
        (_task("completed"), [], "done", None, ["open", "continue"]),
        (_task("failed"), [], "failed", None, ["open", "retry", "continue"]),
        (_task("cancelled"), [], "cancelled", None, ["open"]),
    ],
)
def test_task_state_mapping(task, pending, state, waiting, actions) -> None:
    item = task_work_item(task, pending, controllable=True)
    assert item.state == state
    assert (item.waiting.kind, item.waiting.options) == waiting if waiting else item.waiting is None
    assert item.actions == actions
    assert (item.id, item.open_url) == ("task:t1", "/tasks/t1")


def test_failed_task_reports_its_reason_and_readers_get_no_actions() -> None:
    task = _task("failed", result_data={"failure_reason": "Executor offline"})
    item = task_work_item(task, controllable=False)
    assert item.failure is not None and item.failure.reason == "Executor offline"
    assert item.actions == ["open"]
    # A finished task is continued in a task chat by its owner only.
    assert task_work_item(_task("completed"), controllable=False).actions == ["open"]


def test_project_readers_see_that_work_waits_but_not_the_owners_prompt() -> None:
    item = task_work_item(_task("paused", pause="gate"), controllable=False)
    assert item.state == "waiting_for_you"
    assert (item.waiting.kind, item.waiting.prompt, item.waiting.options) == ("gate", None, [])
    assert item.actions == ["open"]


@pytest.mark.parametrize(
    "link,pending,state,actions",
    [
        (_link("open", "queued"), [], "queued", ["open", "cancel"]),
        (_link("open", "running"), [], "running", ["open", "cancel"]),
        (
            _link("open", "running"),
            [_notice("agent_question", questions=[{"question": "Which branch?"}])],
            "running",
            ["open", "answer", "cancel"],
        ),
        (
            # A person's question next to an agent's still waits for the person.
            _link("open", "running"),
            [
                _notice("agent_question", questions=[{"question": "Which branch?"}]),
                _notice("escalation", tool_name="bash"),
            ],
            "waiting_for_you",
            ["open", "approve", "deny", "cancel"],
        ),
        (
            _link("open", "running"),
            [_notice("step_question", questions=[{"question": "Which branch?"}])],
            "waiting_for_you",
            ["open", "answer", "cancel"],
        ),
        (
            _link("open", "running"),
            [_notice("escalation", tool_name="bash")],
            "waiting_for_you",
            ["open", "approve", "deny", "cancel"],
        ),
        (
            _link("open", "waiting_controller", kind="channel"),
            [],
            "paused",
            ["open", "cancel"],
        ),
        (_link("completed", "completed"), [], "done", ["open"]),
        (_link("closed", "completed"), [], "done", ["open"]),
        # Idle after a completed turn: done, and it can continue.
        (_link("open", "completed"), [], "done", ["open", "cancel"]),
        (_link("open", "idle"), [], "done", ["open", "cancel"]),
        (
            _link("open", "failed", last_error="Model unavailable"),
            [],
            "failed",
            ["open", "retry", "cancel"],
        ),
        (_link("open", "interrupted"), [], "failed", ["open", "retry", "cancel"]),
        (_link("closed", "interrupted"), [], "cancelled", ["open"]),
        (
            _link("closed", "completed", control_metadata={"cancelled_by_user": True}),
            [],
            "cancelled",
            ["open"],
        ),
    ],
)
def test_conversation_state_mapping(link, pending, state, actions) -> None:
    item = conversation_work_item(link, pending, controllable=True)
    assert item.state == state
    assert item.actions == actions
    assert (item.id, item.open_url) == ("conv:mconv_1", "/chat/conv-child")
    assert (item.origin.type, item.origin.id) == ("chat", "conv-controller")
    if state == "failed" and link.last_error:
        assert item.failure.reason == "Model unavailable"


_BOARD = {"origin_type": "app", "origin_id": "pcfg_board", "origin_anchor": "work:ask:k1"}


@pytest.mark.parametrize(
    "link,actions",
    [
        # The owner writes to board work only while its agent is idle.
        (_link("open", "completed", **_BOARD), ["open", "cancel", "send"]),
        (_link("open", "failed", **_BOARD), ["open", "retry", "cancel", "send"]),
        (_link("open", "running", active_turn_id="turn-1", **_BOARD), ["open", "cancel"]),
        (_link("open", "queued", **_BOARD), ["open", "cancel"]),
        (_link("closed", "completed", **_BOARD), ["open"]),
    ],
)
def test_board_work_shows_its_document_origin_and_takes_messages_when_idle(link, actions) -> None:
    item = conversation_work_item(link, [], controllable=True)
    assert item.actions == actions
    assert (item.origin.type, item.origin.id, item.origin.anchor) == (
        "app",
        "pcfg_board",
        "work:ask:k1",
    )


def test_conversation_result_splits_the_deliverable_from_the_agents_message() -> None:
    with_deliverable = _link(
        "open",
        "completed",
        last_result_summary="Deliverable: dlv_abc123 (Disk report)\n\nFound **two** causes.",
        **_BOARD,
    )
    result = conversation_work_item(with_deliverable, [], controllable=True).last_result
    assert (result.summary, result.deliverable_id, result.deliverable_title) == (
        "Found **two** causes.",
        "dlv_abc123",
        "Disk report",
    )

    only_deliverable = _link(
        "open", "completed", last_result_summary="Deliverable: dlv_abc123", **_BOARD
    )
    result = conversation_work_item(only_deliverable, [], controllable=True).last_result
    assert (result.summary, result.deliverable_id, result.deliverable_title) == (
        None,
        "dlv_abc123",
        None,
    )

    plain = _link("open", "completed", last_result_summary="Deliverable: not a lead", **_BOARD)
    assert conversation_work_item(plain, [], controllable=True).last_result.summary == (
        "Deliverable: not a lead"
    )


def test_task_result_lists_the_files_it_produced() -> None:
    task = _task(
        "completed",
        result_summary="Done.",
        result_data={
            "final_deliverable_id": "dlv_final",
            "attachments": [
                {
                    "artifact_id": "art_1",
                    "filename": "plot.png",
                    "mime_type": "image/png",
                    "size_bytes": 12,
                },
                {"url": "https://example.org/x.pdf"},
            ],
        },
    )
    result = task_work_item(task, controllable=True).last_result
    assert result.deliverable_id == "dlv_final"
    assert [(a.artifact_id, a.filename, a.mime_type, a.size_bytes) for a in result.attachments] == [
        ("art_1", "plot.png", "image/png", 12)
    ]


def test_access_missing_and_forbidden_look_the_same(monkeypatch: object, tmp_path: Path) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:
        app = client.app

        async def seed() -> dict[str, str]:
            async with app.state.session_factory() as db:
                for email in (OWNER, OTHER):
                    await create_user(db, email=email, name=email, password_hash="x", role="user")
                await create_agent(db, agent_id="agent-1", owner_email=OWNER, name="A")
                task = await create_task(
                    db, created_by=OWNER, agent_id="agent-1", title="Mine", status="queued"
                )
                controller = await create_conversation(db, OWNER, "agent-1", "web")
                child = await create_conversation(db, OWNER, "agent-1", "agent_work")
                link = await create_managed_conversation_link(
                    db,
                    user_email=OWNER,
                    controller_agent_id="agent-1",
                    controller_conversation_id=controller.conversation_id,
                    controller_session_id="session-controller",
                    target_agent_id="agent-1",
                    target_conversation_id=child.conversation_id,
                    target_session_id=f"session-{child.conversation_id}",
                    title="Research",
                    external=WorkExternal(system="github", key="github:example/repo#1"),
                )
                await db.commit()
                return {"task": f"task:{task.task_id}", "conv": f"conv:{link.link_id}"}

        ids = client.portal.call(seed)
        owner = _auth_headers(app, email=OWNER)
        other = _auth_headers(app, email=OTHER)

        listed = client.get("/api/v1/work-items", headers=owner).json()
        assert {item["id"] for item in listed["items"]} == set(ids.values())
        by_key = client.get(
            "/api/v1/work-items", headers=owner, params={"external_key": "github:example/repo#1"}
        ).json()
        assert [item["id"] for item in by_key["items"]] == [ids["conv"]]
        assert client.get("/api/v1/work-items", headers=other).json()["items"] == []

        missing = client.get("/api/v1/work-items/task:nope", headers=owner)
        for item_id in ids.values():
            forbidden = client.get(f"/api/v1/work-items/{item_id}", headers=other)
            assert (forbidden.status_code, forbidden.json()) == (404, missing.json())
            refused = client.post(f"/api/v1/work-items/{item_id}/cancel", headers=other)
            assert (refused.status_code, refused.json()) == (404, missing.json())

        cancelled = client.post(f"/api/v1/work-items/{ids['task']}/cancel", headers=owner)
        assert cancelled.status_code == 200, cancelled.text
        assert cancelled.json()["state"] == "cancelled"
        again = client.post(f"/api/v1/work-items/{ids['task']}/cancel", headers=owner)
        assert again.status_code == 409

        # A deleted agent conversation is gone from work items too.
        async def delete_child() -> None:
            async with app.state.session_factory() as db:
                link = await db.get(ManagedConversationLink, ids["conv"].removeprefix("conv:"))
                child = await db.get(Conversation, link.target_conversation_id)
                child.status = "deleted"
                await db.commit()

        client.portal.call(delete_child)
        gone = client.get(f"/api/v1/work-items/{ids['conv']}", headers=owner)
        assert (gone.status_code, gone.json()) == (404, missing.json())
        listed = client.get("/api/v1/work-items", headers=owner).json()
        assert [item["id"] for item in listed["items"]] == [ids["task"]]


@pytest_asyncio.fixture(params=["sqlite", "postgresql"])
async def database(request, tmp_path):
    admin = None
    if request.param == "sqlite":
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/work.db")
    else:
        url = os.environ.get("COGNIS_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("COGNIS_TEST_POSTGRES_URL is not configured")
        url = make_url(url).set(drivername="postgresql+asyncpg")
        name = f"work_{uuid.uuid4().hex}"
        admin = create_async_engine(url)
        async with admin.begin() as connection:
            await connection.execute(schema.CreateSchema(name))
        engine = create_async_engine(url, connect_args={"server_settings": {"search_path": name}})
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = create_session_factory(engine)
    async with factory() as db:
        db.add(User(email=OWNER))
        await db.flush()
        await create_agent(db, agent_id="agent-1", owner_email=OWNER, name="A")
        await db.commit()
    try:
        yield engine, factory
    finally:
        await engine.dispose()
        if admin is not None:
            async with admin.begin() as connection:
                await connection.execute(schema.DropSchema(name, cascade=True))
            await admin.dispose()


@pytest.mark.asyncio
async def test_status_and_link_changes_wake_the_work_channel(database) -> None:
    _engine, factory = database
    woken: list[dict[str, int]] = []
    unregister = register_live_work_waker(woken.append)
    try:
        async with factory() as db:
            task = await create_task(
                db, created_by=OWNER, agent_id="agent-1", title="Live", status="running"
            )
            controller = await create_conversation(db, OWNER, "agent-1", "web")
            child = await create_conversation(db, OWNER, "agent-1", "agent_work")
            link = await create_managed_conversation_link(
                db,
                user_email=OWNER,
                controller_agent_id="agent-1",
                controller_conversation_id=controller.conversation_id,
                controller_session_id="session-controller",
                target_agent_id="agent-1",
                target_conversation_id=child.conversation_id,
                target_session_id=f"session-{child.conversation_id}",
                title="Research",
            )
            await db.commit()
            before = await read_live_work_revision(db, OWNER)
        for change in ("task", "link"):
            woken.clear()
            async with factory() as db:
                if change == "task":
                    row = await db.get(Task, task.task_id)
                    row.status = "paused"
                    row.workflow_state = {"pending_pause_type": "gate"}
                else:
                    row = await db.get(ManagedConversationLink, link.link_id)
                    row.turn_state = "completed"
                await db.commit()
                after = await read_live_work_revision(db, OWNER)
            assert after > before
            assert woken and woken[-1][OWNER] == after
            before = after
    finally:
        unregister()


@pytest.mark.asyncio
async def test_active_work_behind_a_long_history_is_one_complete_page(database) -> None:
    _engine, factory = database
    now = datetime.now(UTC)
    async with factory() as db:
        running = await create_task(
            db, created_by=OWNER, agent_id="agent-1", title="Running", status="running"
        )
        running.updated_at = now - timedelta(days=2)
        # Finished work changed more recently than the running task: more rows than one
        # list request looks at (2000).
        await db.execute(
            insert(Task),
            [
                {
                    "task_id": f"done-{index}",
                    "title": "Done",
                    "status": "failed" if index % 2 else "completed",
                    "created_by": OWNER,
                    "agent_id": "agent-1",
                    "completed_at": now - timedelta(days=1, hours=1),
                    "updated_at": now - timedelta(minutes=index),
                }
                for index in range(2100)
            ],
        )
        await db.commit()

    async with factory() as db:
        page = await list_work_items(
            db,
            user_email=OWNER,
            filters=WorkItemFilters(states=("waiting_for_you", "queued", "running", "failed")),
            limit=200,
        )
    assert [item.id for item in page.items] == [f"task:{running.task_id}"]
    assert page.next_cursor is None


@pytest.mark.asyncio
async def test_link_columns_bootstrap_and_migrate(database, monkeypatch) -> None:
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    from cognis.bootstrap import _ensure_work_item_link_columns

    engine, factory = database
    async with factory() as db:
        await create_task(db, created_by=OWNER, agent_id="agent-1", title="Old", status="queued")
        await db.commit()
    migration = import_module("cognis.store.migrations.versions.224_work_item_links")
    task_columns = {
        "origin_type",
        "origin_id",
        "origin_anchor",
        "external_system",
        "external_key",
        "external_url",
        "external_title",
    }
    link_columns = {"external_system", "external_key", "external_url", "external_title"}
    indexes = {
        "tasks": {"ix_tasks_owner_origin", "ix_tasks_owner_external_key"},
        "managed_conversation_links": {"ix_managed_conversation_links_owner_external_key"},
    }

    def shape(sync) -> tuple[set[str], set[str], set[str]]:
        found = inspect(sync)
        return (
            {c["name"] for c in found.get_columns("tasks")} & task_columns,
            {c["name"] for c in found.get_columns("managed_conversation_links")} & link_columns,
            {
                str(i["name"])
                for table in indexes
                for i in found.get_indexes(table)
                if i["name"] in indexes[table]
            },
        )

    every_index = set().union(*indexes.values())
    async with engine.begin() as connection:

        def roundtrip(sync) -> None:
            monkeypatch.setattr(migration, "op", Operations(MigrationContext.configure(sync)))
            migration.downgrade()
            assert shape(sync) == (set(), set(), set())
            _ensure_work_item_link_columns(sync)
            _ensure_work_item_link_columns(sync)
            assert shape(sync) == (task_columns, link_columns, every_index)
            migration.upgrade()
            migration.downgrade()
            migration.upgrade()
            assert shape(sync) == (task_columns, link_columns, every_index)

        await connection.run_sync(roundtrip)
        rows = (await connection.execute(text("SELECT title, origin_type FROM tasks"))).all()
    assert [tuple(row) for row in rows] == [("Old", None)]


def test_paging_merges_tasks_and_conversations_newest_first(
    monkeypatch: object, tmp_path: Path
) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:
        app = client.app

        async def seed() -> list[str]:
            ids: list[str] = []
            async with app.state.session_factory() as db:
                await create_user(db, email=OWNER, name="Owner", password_hash="x", role="user")
                await create_agent(db, agent_id="agent-1", owner_email=OWNER, name="A")
                controller = await create_conversation(db, OWNER, "agent-1", "web")
                for index in range(5):
                    stamp = NOW - timedelta(minutes=index)
                    if index % 2:
                        child = await create_conversation(db, OWNER, "agent-1", "agent_work")
                        link = await create_managed_conversation_link(
                            db,
                            user_email=OWNER,
                            controller_agent_id="agent-1",
                            controller_conversation_id=controller.conversation_id,
                            controller_session_id="session-controller",
                            target_agent_id="agent-1",
                            target_conversation_id=child.conversation_id,
                            target_session_id=f"session-{child.conversation_id}",
                            title=f"Link {index}",
                        )
                        link.updated_at = stamp
                        ids.append(f"conv:{link.link_id}")
                    else:
                        task = await create_task(
                            db,
                            created_by=OWNER,
                            agent_id="agent-1",
                            title=f"Task {index}",
                            status="queued",
                        )
                        task.updated_at = stamp
                        ids.append(f"task:{task.task_id}")
                await db.commit()
                assert await db.get(Conversation, controller.conversation_id) is not None
            return ids

        expected = client.portal.call(seed)
        headers = _auth_headers(app, email=OWNER)
        seen: list[str] = []
        cursor = None
        while True:
            params: dict[str, Any] = {"limit": 2}
            if cursor:
                params["cursor"] = cursor
            page = client.get("/api/v1/work-items", headers=headers, params=params).json()
            seen += [item["id"] for item in page["items"]]
            cursor = page["next_cursor"]
            if not cursor:
                break
        assert seen == expected


def test_managed_conversation_lists_its_agents_todos(monkeypatch: object, tmp_path: Path) -> None:
    from cognis.store.queries import replace_conversation_todos

    with _create_test_client(monkeypatch, tmp_path) as client:
        app = client.app

        async def seed() -> str:
            async with app.state.session_factory() as db:
                await create_user(db, email=OWNER, name="Owner", password_hash="x", role="user")
                await create_agent(db, agent_id="agent-1", owner_email=OWNER, name="A")
                controller = await create_conversation(db, OWNER, "agent-1", "web")
                child = await create_conversation(db, OWNER, "agent-1", "agent_work")
                link = await create_managed_conversation_link(
                    db,
                    user_email=OWNER,
                    controller_agent_id="agent-1",
                    controller_conversation_id=controller.conversation_id,
                    controller_session_id="session-controller",
                    target_agent_id="agent-1",
                    target_conversation_id=child.conversation_id,
                    target_session_id="session-child",
                    title="Child work",
                )
                await replace_conversation_todos(
                    db,
                    child.conversation_id,
                    [
                        {"content": "Read", "status": "completed"},
                        {"content": "Fix", "status": "in_progress"},
                    ],
                )
                await db.commit()
                return f"conv:{link.link_id}"

        item_id = client.portal.call(seed)
        listed = client.get("/api/v1/work-items", headers=_auth_headers(app, email=OWNER)).json()
        assert [(item["id"], item["todos"]) for item in listed["items"]] == [
            (
                item_id,
                [
                    {"content": "Read", "status": "completed"},
                    {"content": "Fix", "status": "in_progress"},
                ],
            )
        ]


def test_draft_task_is_not_listed_until_started(monkeypatch: object, tmp_path: Path) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:
        app = client.app

        async def seed() -> str:
            async with app.state.session_factory() as db:
                await create_user(db, email=OWNER, name="Owner", password_hash="x", role="user")
                await create_agent(db, agent_id="agent-1", owner_email=OWNER, name="A")
                task = await create_task(
                    db, created_by=OWNER, agent_id="agent-1", title="Idea", status="draft"
                )
                await db.commit()
                return f"task:{task.task_id}"

        async def start(item_id: str) -> None:
            async with app.state.session_factory() as db:
                task = await db.get(Task, item_id.removeprefix("task:"))
                assert task is not None
                task.status = "queued"
                await db.commit()

        item_id = client.portal.call(seed)
        headers = _auth_headers(app, email=OWNER)
        assert client.get("/api/v1/work-items", headers=headers).json()["items"] == []
        assert client.get(f"/api/v1/work-items/{item_id}", headers=headers).status_code == 404

        client.portal.call(start, item_id)
        listed = client.get("/api/v1/work-items", headers=headers).json()["items"]
        assert [(item["id"], item["state"]) for item in listed] == [(item_id, "queued")]
        assert client.get(f"/api/v1/work-items/{item_id}", headers=headers).status_code == 200


def test_state_filter_accepts_several_states(monkeypatch: object, tmp_path: Path) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:
        app = client.app

        async def seed() -> dict[str, str]:
            ids: dict[str, str] = {}
            async with app.state.session_factory() as db:
                await create_user(db, email=OWNER, name="Owner", password_hash="x", role="user")
                await create_agent(db, agent_id="agent-1", owner_email=OWNER, name="A")
                for status in ("queued", "running", "completed", "failed"):
                    task = await create_task(
                        db, created_by=OWNER, agent_id="agent-1", title=status, status=status
                    )
                    ids[status] = f"task:{task.task_id}"
                    if status == "failed":
                        task.completed_at = datetime.now(UTC) - timedelta(hours=1)
                await db.commit()
            return ids

        ids = client.portal.call(seed)
        headers = _auth_headers(app, email=OWNER)
        page = client.get(
            "/api/v1/work-items", headers=headers, params=[("state", "queued"), ("state", "failed")]
        ).json()
        assert {item["id"] for item in page["items"]} == {ids["queued"], ids["failed"]}
        refused = client.get("/api/v1/work-items", headers=headers, params={"state": "nonsense"})
        assert refused.status_code == 422


def test_failed_work_is_recent_and_not_replaced(monkeypatch: object, tmp_path: Path) -> None:
    now = datetime.now(UTC)

    def hours_ago(hours: float) -> datetime:
        return now - timedelta(hours=hours)

    with _create_test_client(monkeypatch, tmp_path) as client:
        app = client.app

        async def seed() -> tuple[set[str], set[str]]:
            shown: set[str] = set()
            hidden: set[str] = set()
            scratch: set[str] = set()
            async with app.state.session_factory() as db:
                await create_user(db, email=OWNER, name="Owner", password_hash="x", role="user")
                await create_agent(db, agent_id="agent-1", owner_email=OWNER, name="A")

                async def add(
                    bucket: set[str],
                    status: str,
                    *,
                    done: float | None = None,
                    created: float = 30,
                    bumped: float = 0.1,
                    scheduled: bool = False,
                    schedule: str | None = None,
                    origin: tuple[str, str, str | None] | None = None,
                ) -> None:
                    task = await create_task(
                        db,
                        created_by=OWNER,
                        agent_id="agent-1",
                        title="Run",
                        status=status,
                        source_type="scheduler" if schedule else "api",
                        source_ref=schedule,
                    )
                    task.created_at = hours_ago(created)
                    task.completed_at = hours_ago(done) if done is not None else None
                    # Later bookkeeping bumps updated_at; it must not decide anything.
                    task.updated_at = hours_ago(bumped)
                    task.scheduled_for = hours_ago(created) if scheduled else None
                    if origin:
                        task.origin_type, task.origin_id, task.origin_anchor = origin
                    bucket.add(f"task:{task.task_id}")

                # Fresh failure nobody replaced.
                await add(shown, "failed", done=2)
                # 30 h old, though its row was touched a minute ago.
                await add(hidden, "failed", done=30)
                # Same schedule succeeded afterwards.
                await add(hidden, "failed", done=5, schedule="sched-a")
                await add(scratch, "completed", done=2, schedule="sched-a", scheduled=True)
                # A success before the failure, or of another schedule, replaces nothing.
                await add(shown, "failed", done=5, schedule="sched-b")
                await add(scratch, "completed", done=8, schedule="sched-b", scheduled=True)
                await add(scratch, "completed", done=1, schedule="sched-other", scheduled=True)
                # The next fire is only running, not a successful run.
                await add(shown, "failed", done=5, schedule="sched-c")
                await add(scratch, "running", created=1, schedule="sched-c", scheduled=True)
                # Same origin and anchor succeeded afterwards; another anchor does not count.
                await add(hidden, "failed", done=5, origin=("chat", "c1", "turn:1"))
                await add(scratch, "completed", done=1, origin=("chat", "c1", "turn:1"))
                await add(shown, "failed", done=5, origin=("chat", "c1", "turn:3"))
                await add(scratch, "completed", done=1, origin=("chat", "c1", "turn:2"))
                # Chat work has no anchor: another task from the same chat replaces nothing.
                await add(shown, "failed", done=5, origin=("chat", "c2", None))
                await add(scratch, "completed", done=1, origin=("chat", "c2", None))
                # A document action that later succeeded no longer lists its failure.
                await add(hidden, "failed", done=5, origin=("document", "d1", "action:y"))
                await add(scratch, "completed", done=1, origin=("document", "d1", "action:y"))
                # Another action of the same document does not replace it.
                await add(shown, "failed", done=5, origin=("document", "d1", "action:z"))
                # A retry started after the failure.
                await add(hidden, "failed", done=5, origin=("document", "d1", "action:x"))
                await add(scratch, "running", created=3, origin=("document", "d1", "action:x"))
                # Three failed presses of one button leave one row: the newest.
                await add(
                    hidden, "failed", created=10, done=9, origin=("document", "d2", "action:w")
                )
                await add(
                    hidden, "failed", created=8, done=7, origin=("document", "d2", "action:w")
                )
                await add(shown, "failed", created=6, done=5, origin=("document", "d2", "action:w"))

                async def link(bucket: set[str], **values: Any) -> None:
                    controller = await create_conversation(db, OWNER, "agent-1", "web")
                    child = await create_conversation(db, OWNER, "agent-1", "agent_work")
                    row = await create_managed_conversation_link(
                        db,
                        user_email=OWNER,
                        controller_agent_id="agent-1",
                        controller_conversation_id=controller.conversation_id,
                        controller_session_id="session-controller",
                        target_agent_id="agent-1",
                        target_conversation_id=child.conversation_id,
                        target_session_id=f"session-{child.conversation_id}",
                        title="Research",
                    )
                    row.conversation_state = "open"
                    row.turn_state = "failed"
                    row.completed_at = hours_ago(2)
                    for name, value in values.items():
                        setattr(row, name, value)
                    bucket.add(f"conv:{row.link_id}")

                await link(shown)
                await link(hidden, completed_at=hours_ago(30))
                await link(hidden, control_metadata={"cancelled_by_user": True})
                await db.commit()
            return shown, hidden

        shown, hidden = client.portal.call(seed)
        headers = _auth_headers(app, email=OWNER)

        def listed(**params: Any) -> list[dict[str, Any]]:
            response = client.get("/api/v1/work-items", headers=headers, params=params)
            assert response.status_code == 200, response.text
            return response.json()["items"]

        failed = {item["id"] for item in listed(state="failed", limit=200)}
        assert failed == shown
        # Hidden failures stay failed on the task and open by ID.
        for item_id in hidden:
            assert client.get(f"/api/v1/work-items/{item_id}", headers=headers).status_code == 200

        # The dashboard reads these states in one request; its failed count is the API's.
        dashboard = listed(
            state=["waiting_for_you", "queued", "running", "paused", "failed"], limit=200
        )
        assert sum(item["state"] == "failed" for item in dashboard) == len(shown)

        # The list_work_items tool and the REST route read the same projection.
        async def from_core() -> set[str]:
            async with app.state.session_factory() as db:
                page = await list_work_items(
                    db,
                    user_email=OWNER,
                    filters=WorkItemFilters(states=("failed",)),
                    limit=200,
                )
            return {item.id for item in page.items}

        assert client.portal.call(from_core) == shown


def test_a_tool_line_is_no_result_and_no_reason() -> None:
    done = task_work_item(
        _task("completed", result_summary="Tool 'data_sql' completed."), controllable=True
    )
    assert done.last_result is None
    for stored, shown in (
        ("Tool 'data_sql' failed.", None),
        ("Tool 'data_sql' failed: The file is locked.", "The file is locked."),
        ("No answer in time.", "No answer in time."),
    ):
        failed = task_work_item(_task("failed", result_summary=stored), controllable=True)
        assert failed.failure is not None and failed.failure.reason == shown


def test_a_finished_button_with_nothing_to_show_is_no_work(
    monkeypatch: object, tmp_path: Path
) -> None:
    with _create_test_client(monkeypatch, tmp_path) as client:
        app = client.app

        async def seed() -> dict[str, str]:
            async with app.state.session_factory() as db:
                await create_user(db, email=OWNER, name="Owner", password_hash="x", role="user")
                await create_agent(db, agent_id="agent-1", owner_email=OWNER, name="A")
                ids = {}
                for name, source, anchor, status, summary in (
                    ("sweep", "deliverable_action", "action:sweep_now", "completed", TOOL_LINE),
                    ("drop", "deliverable_action", "action:drop:t:1", "completed", TOOL_LINE),
                    ("going", "deliverable_action", "action:sweep_now", "running", None),
                    ("told", "deliverable_action", "action:order", "completed", "Two ordered."),
                    ("work", "deliverable_work", "work:plan:t:1", "completed", TOOL_LINE),
                ):
                    task = await create_task(
                        db,
                        created_by=OWNER,
                        agent_id="agent-1",
                        title=name,
                        status=status,
                        source_type=source,
                    )
                    task.origin_type, task.origin_id, task.origin_anchor = "document", "d1", anchor
                    task.result_summary = summary
                    ids[f"task:{task.task_id}"] = name
                await db.commit()
                return ids

        ids = client.portal.call(seed)
        headers = _auth_headers(app, email=OWNER)

        def listed(**params: str) -> set[str]:
            page = client.get(
                "/api/v1/work-items",
                headers=headers,
                params={"origin_type": "document", "origin_id": "d1", **params},
            )
            assert TOOL_LINE not in page.text
            return {ids[item["id"]] for item in page.json()["items"]}

        assert listed() == {"going", "told", "work"}
        assert listed(include_history="true") == {"sweep", "drop", "going", "told", "work"}
