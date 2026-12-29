"""The dock's open items: one list per person and scope, shared by their devices."""

from __future__ import annotations

import asyncio
import importlib
import os
import uuid
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import pytest
import pytest_asyncio
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, create_async_engine

from cognis.api.app import create_app
from cognis.api.models import MAX_DOCK_OPEN_ITEMS
from cognis.core.dock_open_items import (
    DockOpenItemError,
    DockOpenItemNotFoundError,
    DockOpenItemsService,
)
from cognis.core.events import EventType
from cognis.runtime_context import RuntimeAccessContext
from cognis.store.database import create_session_factory
from cognis.store.models import Base, Conversation
from cognis.store.queries import (
    create_agent,
    create_conversation,
    create_project,
    create_project_grant,
    create_task,
    create_user,
    revoke_project_grant,
)
from cognis.tools.builtin.dashboard_dock import build_dashboard_dock_tool_handlers
from cognis.tools.registry import ToolExecutionContext

OWNER = "owner@example.com"
OTHER = "other@example.com"
MIGRATION = "cognis.store.migrations.versions.229_dock_open_items"


@pytest_asyncio.fixture(params=["sqlite", "postgresql"])
async def engine(request: pytest.FixtureRequest, tmp_path: Path) -> AsyncIterator[AsyncEngine]:
    """An empty database of each dialect; PostgreSQL gets its own schema."""
    if request.param == "sqlite":
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'dock.db'}")
        yield engine
        await engine.dispose()
        return
    url = os.environ.get("COGNIS_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("COGNIS_TEST_POSTGRES_URL is not configured")
    url = url.replace("postgresql://", "postgresql+asyncpg://", 1)
    schema = f"dock_open_{uuid.uuid4().hex[:12]}"
    admin = create_async_engine(url)
    async with admin.begin() as connection:
        await connection.execute(sa.text(f'CREATE SCHEMA "{schema}"'))
    engine = create_async_engine(
        url,
        pool_size=12,
        connect_args={"server_settings": {"search_path": schema, "timezone": "UTC"}},
    )
    try:
        yield engine
    finally:
        await engine.dispose()
        async with admin.begin() as connection:
            await connection.execute(sa.text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        await admin.dispose()


@pytest_asyncio.fixture
async def factory(engine: AsyncEngine) -> Callable[[], AsyncSession]:
    """The schema with two people, each with an agent and chats, and the owner's project."""
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    session_factory = create_session_factory(engine)
    async with session_factory() as session:
        for email, agent_id in ((OWNER, "alpha"), (OTHER, "beta")):
            await create_user(session, email, email.split("@")[0], "hash")
            await create_agent(session, agent_id=agent_id, owner_email=email, name=agent_id)
        await create_agent(session, agent_id="gamma", owner_email=OWNER, name="gamma")
        for index in range(MAX_DOCK_OPEN_ITEMS + 10):
            await create_conversation(
                session,
                OWNER,
                "alpha",
                "web",
                conversation_id=f"conv_{index}",
                title=f"Chat {index}",
            )
        await create_conversation(
            session,
            OWNER,
            "alpha",
            "web",
            conversation_id="conv_main",
            context_data={"kind": "agent_direct"},
        )
        await create_conversation(session, OTHER, "beta", "web", conversation_id="conv_theirs")
        await create_project(session, owner_email=OWNER, name="Garden", project_id="proj_garden")
        await create_task(session, created_by=OTHER, agent_id="beta", title="Their task")
        await session.commit()
    return session_factory


def keys(items: list[object]) -> list[str]:
    return [item.item for item in items.items]  # type: ignore[attr-defined]


@pytest.mark.asyncio
async def test_open_touch_and_close_change_one_list_most_recent_first(
    factory: Callable[[], AsyncSession],
) -> None:
    service = DockOpenItemsService(factory, None)
    await service.open(OWNER, "conversation:conv_1")
    await service.open(OWNER, "agent:alpha")
    opened = await service.open(OWNER, "conversation:conv_main")
    assert keys(opened) == ["conversation:conv_main", "agent:alpha", "conversation:conv_1"]
    # What another device needs to show an item it did not open.
    main, agent, chat = opened.items
    assert (main.agent_id, main.main_chat) == ("alpha", True)
    assert (agent.title, agent.agent_id) == ("alpha", "alpha")
    assert (chat.title, chat.main_chat) == ("Chat 1", False)

    touched = await service.touch(OWNER, "conversation:conv_1")
    assert keys(touched) == ["conversation:conv_1", "conversation:conv_main", "agent:alpha"]
    assert touched.items[0].opened_at == chat.opened_at
    assert touched.items[0].last_active_at > chat.last_active_at
    # Every change moves the list's revision on, so a device can tell an older answer from a newer one.
    assert touched.revision == opened.revision + 1
    unchanged = await service.touch(OWNER, "conversation:conv_9")
    assert unchanged.revision == touched.revision == (await service.list(OWNER)).revision

    # Opening an open item moves it to the front and keeps one entry.
    assert keys(await service.open(OWNER, "agent:alpha"))[0] == "agent:alpha"
    assert keys(await service.close(OWNER, "conversation:conv_main")) == [
        "agent:alpha",
        "conversation:conv_1",
    ]
    # A touch after a close on another device does not bring the item back; closing twice is fine.
    assert keys(await service.touch(OWNER, "conversation:conv_main")) == [
        "agent:alpha",
        "conversation:conv_1",
    ]
    assert keys(await service.close(OWNER, "conversation:conv_main")) == [
        "agent:alpha",
        "conversation:conv_1",
    ]
    # The main dashboard and the project keep separate lists.
    assert keys(await service.list(OWNER, "proj_garden")) == []
    assert keys(await service.open(OWNER, "conversation:conv_2", "proj_garden")) == [
        "conversation:conv_2"
    ]
    assert keys(await service.list(OWNER)) == ["agent:alpha", "conversation:conv_1"]
    with pytest.raises(DockOpenItemError, match="Invalid open item"):
        await service.open(OWNER, "project:proj_garden")


@pytest.mark.asyncio
async def test_a_full_scope_drops_its_least_recently_active_item(
    factory: Callable[[], AsyncSession],
) -> None:
    service = DockOpenItemsService(factory, None)
    assert MAX_DOCK_OPEN_ITEMS == 30
    for index in range(MAX_DOCK_OPEN_ITEMS):
        await service.open(OWNER, f"conversation:conv_{index}")
    # conv_0 was opened first but used since, so conv_1 is the least recently active.
    await service.touch(OWNER, "conversation:conv_0")
    items = await service.open(OWNER, f"conversation:conv_{MAX_DOCK_OPEN_ITEMS}")
    assert len(items.items) == MAX_DOCK_OPEN_ITEMS
    assert keys(items)[0] == f"conversation:conv_{MAX_DOCK_OPEN_ITEMS}"
    assert "conversation:conv_1" not in keys(items)
    assert "conversation:conv_0" in keys(items)


@pytest.mark.asyncio
async def test_concurrent_operations_from_two_devices_lose_no_item(
    factory: Callable[[], AsyncSession],
) -> None:
    phone = DockOpenItemsService(factory, None)
    desktop = DockOpenItemsService(factory, None)
    await phone.open(OWNER, "conversation:conv_0")
    opens = [f"conversation:conv_{index}" for index in range(1, 9)]
    await asyncio.gather(
        *((phone if index % 2 else desktop).open(OWNER, item) for index, item in enumerate(opens)),
        desktop.close(OWNER, "conversation:conv_0"),
    )
    assert sorted(keys(await phone.list(OWNER))) == sorted(opens)

    # Opens that fill the scope at the same time keep exactly the cap: each one counts the others.
    await phone.open(OWNER, "agent:alpha")
    more = [f"conversation:conv_{index}" for index in range(9, 9 + MAX_DOCK_OPEN_ITEMS)]
    await asyncio.gather(
        *((phone if index % 2 else desktop).open(OWNER, item) for index, item in enumerate(more))
    )
    final = keys(await desktop.list(OWNER))
    assert len(final) == MAX_DOCK_OPEN_ITEMS
    assert set(more) <= set(final)

    # Both devices open the same item at once: it is there once, and neither fails.
    await asyncio.gather(
        phone.open(OWNER, "conversation:conv_0"), desktop.open(OWNER, "conversation:conv_0")
    )
    again = keys(await phone.list(OWNER))
    assert (again[0], again.count("conversation:conv_0"), len(again)) == (
        "conversation:conv_0",
        1,
        MAX_DOCK_OPEN_ITEMS,
    )


@pytest.mark.asyncio
async def test_items_are_the_owners_and_unreadable_ones_drop_out(
    factory: Callable[[], AsyncSession],
) -> None:
    service = DockOpenItemsService(factory, None)
    # Someone else's chat is refused exactly like a chat that does not exist.
    with pytest.raises(DockOpenItemNotFoundError) as foreign:
        await service.open(OWNER, "conversation:conv_theirs")
    with pytest.raises(DockOpenItemNotFoundError) as missing:
        await service.open(OWNER, "conversation:conv_nothing")
    assert str(foreign.value).split(" is ")[1] == str(missing.value).split(" is ")[1]
    async with factory() as session:
        their_task = await session.scalar(sa.text("SELECT task_id FROM tasks"))
    with pytest.raises(DockOpenItemNotFoundError):
        await service.open(OWNER, f"task:{their_task}")
    with pytest.raises(DockOpenItemNotFoundError):
        await service.open(OWNER, "agent:beta")
    # Another person's list is their own.
    await service.open(OTHER, "conversation:conv_theirs")
    assert keys(await service.list(OWNER)) == []

    await service.open(OWNER, "conversation:conv_3")
    await service.open(OWNER, "conversation:conv_4")
    async with factory() as session:
        row = await session.get(Conversation, "conv_3")
        assert row is not None
        row.status = "deleted"
        await session.commit()
    # The chat that went away is left out without an error; the rest stays.
    assert keys(await service.list(OWNER)) == ["conversation:conv_4"]

    # A project's list needs a role on the project; no project and no role look the same.
    with pytest.raises(DockOpenItemNotFoundError, match="Project not found"):
        await service.list(OTHER, "proj_garden")
    with pytest.raises(DockOpenItemNotFoundError, match="Project not found"):
        await service.open(OTHER, "conversation:conv_theirs", "proj_nothing")
    async with factory() as session:
        grant = await create_project_grant(
            session, project_id="proj_garden", granted_by=OWNER, grantee_user_email=OTHER
        )
        await session.commit()
    assert keys(await service.open(OTHER, "conversation:conv_theirs", "proj_garden")) == [
        "conversation:conv_theirs"
    ]
    async with factory() as session:
        await revoke_project_grant(session, grant.grant_id)
        await session.commit()
    with pytest.raises(DockOpenItemNotFoundError, match="Project not found"):
        await service.list(OTHER, "proj_garden")
    with pytest.raises(DockOpenItemNotFoundError, match="Project not found"):
        await service.close(OTHER, "conversation:conv_theirs", "proj_garden")


@pytest.mark.asyncio
async def test_migration_and_startup_bootstrap_are_idempotent(engine: AsyncEngine) -> None:
    module = importlib.import_module(MIGRATION)
    ours = {"dock_open_items", "dock_open_item_scopes"}
    others = [table for table in Base.metadata.sorted_tables if table.name not in ours]

    def migrate(connection: sa.Connection, step: str) -> None:
        original = module.op
        module.op = Operations(MigrationContext.configure(connection))
        try:
            getattr(module, step)()
        finally:
            module.op = original

    def shape(connection: sa.Connection) -> dict[str, tuple[list[str], ...]]:
        inspector = sa.inspect(connection)
        return {
            table: (
                sorted(column["name"] for column in inspector.get_columns(table)),
                sorted(inspector.get_pk_constraint(table)["constrained_columns"]),
                sorted(index["name"] for index in inspector.get_indexes(table)),
                [fk["referred_table"] for fk in inspector.get_foreign_keys(table)],
            )
            for table in sorted(ours)
        }

    expected = {
        "dock_open_item_scopes": (
            ["revision", "scope", "user_email"],
            ["scope", "user_email"],
            [],
            ["users"],
        ),
        "dock_open_items": (
            ["item_id", "kind", "last_active_at", "opened_at", "scope", "user_email"],
            ["item_id", "kind", "scope", "user_email"],
            ["ix_dock_open_items_scope_recency"],
            ["users"],
        ),
    }
    async with engine.begin() as connection:
        await connection.run_sync(lambda sync: Base.metadata.create_all(sync, tables=others))
        await connection.run_sync(migrate, "upgrade")
        await connection.run_sync(migrate, "upgrade")
        migrated = await connection.run_sync(shape)
        # Startup bootstrap after the migration, twice: nothing changes.
        await connection.run_sync(Base.metadata.create_all)
        await connection.run_sync(Base.metadata.create_all)
        assert await connection.run_sync(shape) == migrated == expected
        await connection.run_sync(migrate, "downgrade")
        await connection.run_sync(migrate, "downgrade")
        tables = await connection.run_sync(lambda sync: sa.inspect(sync).get_table_names())
        assert not ours & set(tables)
        # A database the startup bootstrap created first is left as it is by the migration.
        await connection.run_sync(Base.metadata.create_all)
        await connection.run_sync(migrate, "upgrade")
        assert await connection.run_sync(shape) == expected


def test_routes_announce_changes_and_hide_what_is_not_the_callers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("COGNIS_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("COGNIS_HOST", "127.0.0.1")
    with TestClient(create_app()) as client:
        app = client.app

        async def seed() -> None:
            async with app.state.session_factory() as session:  # type: ignore[attr-defined]
                for email, agent_id in ((OWNER, "alpha"), (OTHER, "beta")):
                    await create_user(session, email, email.split("@")[0], "hash")
                    await create_agent(session, agent_id=agent_id, owner_email=email, name=agent_id)
                await create_conversation(session, OWNER, "alpha", "web", conversation_id="conv_a")
                await create_conversation(session, OTHER, "beta", "web", conversation_id="conv_b")
                await session.commit()

        client.portal.call(seed)
        token = app.state.auth_provider.sign_access_token(OWNER, "Owner", "user")  # type: ignore[attr-defined]
        headers = {"Authorization": f"Bearer {token}"}
        url = "/api/v1/user-preferences/dock-open-items"
        announced: list[dict[str, object]] = []

        async def capture(event: object) -> None:
            announced.append(dict(event.data))  # type: ignore[attr-defined]

        app.state.event_bus.subscribe(EventType.DOCK_OPEN_ITEMS_CHANGED, capture)  # type: ignore[attr-defined]

        opened = client.post(url, headers=headers, json={"action": "open", "item": "agent:alpha"})
        assert opened.status_code == 200
        assert [item["item"] for item in opened.json()["items"]] == ["agent:alpha"]
        assert announced == [{"user_email": OWNER}]
        foreign = client.post(
            url, headers=headers, json={"action": "open", "item": "conversation:conv_b"}
        )
        missing = client.post(
            url, headers=headers, json={"action": "open", "item": "conversation:conv_x"}
        )
        assert [foreign.status_code, missing.status_code] == [404, 404]
        assert foreign.json()["error"]["code"] == missing.json()["error"]["code"] == "not_found"
        project = client.get(url, headers=headers, params={"project_id": "proj_nothing"})
        assert project.status_code == 404
        malformed = client.post(url, headers=headers, json={"action": "open", "item": "agent"})
        assert malformed.status_code == 422
        listed = client.get(url, headers=headers).json()
        assert listed["project_id"] is None
        assert [item["item"] for item in listed["items"]] == ["agent:alpha"]
        # Nothing changed, so nothing is announced.
        client.post(url, headers=headers, json={"action": "close", "item": "conversation:conv_a"})
        assert announced == [{"user_email": OWNER}]

        handler = build_dashboard_dock_tool_handlers(
            app.state.user_preferences,  # type: ignore[attr-defined]
            app.state.dock_open_items,  # type: ignore[attr-defined]
            RuntimeAccessContext(user_email=OWNER, agent_id="alpha"),
        )["dashboard_dock"]
        context = ToolExecutionContext(executor_handle=None, runtime_metadata={})  # type: ignore[arg-type]

        async def run(arguments: dict[str, object]) -> dict[str, object]:
            return await handler(arguments, context)

        listed_by_tool = client.portal.call(run, {"action": "list_open"})
        assert [item["item"] for item in listed_by_tool["open"]] == ["agent:alpha"]  # type: ignore[index]
        closed = client.portal.call(run, {"action": "close_open", "item": "agent:alpha"})
        assert closed == {"project_id": None, "open": []}
        assert client.get(url, headers=headers).json()["items"] == []
        with pytest.raises(DockOpenItemError):
            client.portal.call(run, {"action": "close_open", "item": "app:pc_notes"})
        with pytest.raises(DockOpenItemNotFoundError):
            client.portal.call(run, {"action": "list_open", "project_id": "proj_nothing"})
