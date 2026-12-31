"""Generated and manual conversation topic icons: parsing, storage rules, backfill, tool."""

from __future__ import annotations

import asyncio
import os
import uuid
from datetime import UTC, datetime, timedelta
from importlib import import_module
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from sqlalchemy import inspect, schema, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from cognis.core.a2a_remote import REMOTE_AGENT_ID
from cognis.core.conversation_icons import (
    ALLOWED_ICON_NAMES,
    ConversationIconBackfill,
    apply_manual_title_and_icon,
    normalize_icon_input,
    split_title_and_icon,
)
from cognis.core.conversation_titles import ConversationTitleService
from cognis.core.events import EventType
from cognis.core.invariants import UntitledConversationReconciler
from cognis.store.database import create_session_factory
from cognis.store.models import Agent, Base, Conversation, Session, User
from cognis.tools.builtin.conversations import build_conversation_tool_handlers
from cognis.tools.registry import ToolExecutionContext
from tests.unit.test_untitled_conversation_recovery import completion, page, user_event

OWNER = "reader@example.com"
OTHER = "other@example.com"


@pytest_asyncio.fixture(params=["sqlite", "postgresql"])
async def database(request, tmp_path):
    admin = None
    if request.param == "sqlite":
        engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/icons.db")
    else:
        url = os.environ.get("COGNIS_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("COGNIS_TEST_POSTGRES_URL is not configured")
        url = make_url(url).set(drivername="postgresql+asyncpg")
        name = f"icons_{uuid.uuid4().hex}"
        admin = create_async_engine(url)
        async with admin.begin() as connection:
            await connection.execute(schema.CreateSchema(name))
        engine = create_async_engine(url, connect_args={"server_settings": {"search_path": name}})
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = create_session_factory(engine)
    async with factory() as db:
        db.add_all([User(email=OWNER), User(email=OTHER), User(email="viewer@example.com")])
        await db.flush()
        db.add(Agent(agent_id="shared-agent", owner_email=OTHER, name="Shared"))
        await db.commit()
    try:
        yield engine, factory
    finally:
        await engine.dispose()
        if admin is not None:
            async with admin.begin() as connection:
                await connection.execute(schema.DropSchema(name, cascade=True))
            await admin.dispose()


async def seed(factory, cid="conversation", **values):
    async with factory() as db:
        db.add(
            Conversation(
                conversation_id=cid,
                user_email=values.pop("user_email", OWNER),
                agent_id=values.pop("agent_id", "shared-agent"),
                context_type="web",
                **values,
            )
        )
        await db.flush()
        db.add(
            Session(
                session_id=f"{cid}-session",
                intaris_session_id=f"{cid}-intaris",
                conversation_id=cid,
                user_email=OWNER,
                agent_id="shared-agent",
                status="completed",
                started_at=datetime.now(UTC) - timedelta(days=2),
            )
        )
        await db.commit()


async def stored(factory, cid="conversation"):
    async with factory() as db:
        row = await db.get(Conversation, cid)
        return row.title, row.icon, row.icon_source


def titles(factory, output):
    llm = SimpleNamespace(generate=AsyncMock(return_value=completion(output)))
    bus = SimpleNamespace(publish=AsyncMock())
    guardrails = SimpleNamespace(read_events=AsyncMock(return_value=page(user_event())))
    return ConversationTitleService(factory, guardrails, llm, bus), llm, bus


@pytest.mark.parametrize(
    "output,title,icon",
    [
        ("Trip to Rome\nIcon: plane", "Trip to Rome", "lucide:plane"),
        ("Trip to Rome\n  icon:  `lucide:Plane`.", "Trip to Rome", "lucide:plane"),
        # A bad or missing icon slot means no icon, never a changed title.
        ("Trip to Rome\nIcon: arrow-right", "Trip to Rome", None),
        ("Trip to Rome\nIcon: banana-split", "Trip to Rome", None),
        ("Trip to Rome\nIcon:", "Trip to Rome", None),
        ("Trip to Rome", "Trip to Rome", None),
        ("Icon: rocket", "Icon: rocket", None),
        ("\nTrip to Rome\n\nIcon: rocket\n", "Trip to Rome", "lucide:rocket"),
        # Unlabelled lines stay title text, joined as before, even one word.
        ("Quarterly budget\nForecast", "Quarterly budget Forecast", None),
        ("Quarterly budget\nand forecast", "Quarterly budget and forecast", None),
        (
            "Quarterly budget\nand forecast\nIcon: receipt",
            "Quarterly budget and forecast",
            "lucide:receipt",
        ),
    ],
)
def test_title_output_splits_into_title_and_allowlisted_icon(output, title, icon):
    assert split_title_and_icon(output) == (title, icon)


def test_icon_input_accepts_only_allowlisted_lucide_ids():
    assert normalize_icon_input("lucide:rocket") == "lucide:rocket"
    assert normalize_icon_input(" rocket ") == "lucide:rocket"
    assert normalize_icon_input("") is None
    assert normalize_icon_input(None) is None
    for bad in ("lucide:arrow-right", "mdi:rocket", "lucide:", "../rocket"):
        with pytest.raises(ValueError):
            normalize_icon_input(bad)
    assert 250 <= len(ALLOWED_ICON_NAMES) <= 350
    assert not [name for name in ALLOWED_ICON_NAMES if "arrow" in name or "chevron" in name]


@pytest.mark.asyncio
async def test_title_call_stores_the_icon_with_the_title_and_publishes_both(database):
    _, factory = database
    await seed(factory)
    service, llm, bus = titles(factory, "Trip to Rome\nIcon: plane")
    reconciler = UntitledConversationReconciler(factory, service._guardrails, bus, llm)
    assert await reconciler.reconcile() == 1
    assert await stored(factory) == ("Trip to Rome", "lucide:plane", "cognis")
    published = bus.publish.call_args.args[0]
    assert published.type == EventType.CONVERSATION_UPDATED
    assert published.data == {
        "conversation_id": "conversation",
        "title": "Trip to Rome",
        "icon": "lucide:plane",
    }
    prompt = llm.generate.call_args.args[0][0]["content"]
    assert "rocket" in prompt and "arrow-right" not in prompt


@pytest.mark.asyncio
@pytest.mark.parametrize("output", ["Trip to Rome\nIcon: banana-split", "Trip to Rome"])
async def test_bad_or_missing_icon_line_keeps_the_title(database, output):
    _, factory = database
    await seed(factory)
    service, llm, bus = titles(factory, output)
    reconciler = UntitledConversationReconciler(factory, service._guardrails, bus, llm)
    assert await reconciler.reconcile() == 1
    assert await stored(factory) == ("Trip to Rome", None, "unset")
    assert bus.publish.call_args.args[0].data == {
        "conversation_id": "conversation",
        "title": "Trip to Rome",
    }


@pytest.mark.asyncio
async def test_agent_main_chat_gets_neither_title_nor_icon(database):
    _, factory = database
    await seed(factory, context_data={"kind": "agent_direct"})
    service, llm, bus = titles(factory, "Trip to Rome\nIcon: plane")
    reconciler = UntitledConversationReconciler(factory, service._guardrails, bus, llm)
    assert await reconciler.reconcile() == 0
    await seed(factory, "titled-direct", title="Main", context_data={"kind": "agent_direct"})
    assert not await service.generate_icon(conversation_id="titled-direct", user_email=OWNER)
    llm.generate.assert_not_awaited()
    assert await stored(factory, "titled-direct") == ("Main", None, "unset")


@pytest.mark.asyncio
async def test_no_model_here_works_for_a_chat_with_an_agent_of_another_instance(database):
    _, factory = database
    async with factory() as db:
        db.add(Agent(agent_id=REMOTE_AGENT_ID, owner_email=OTHER, name="Remote"))
        await db.commit()
    await seed(factory, title="Trip to Rome", agent_id=REMOTE_AGENT_ID)
    service, llm, _ = titles(factory, "plane")
    backfill = ConversationIconBackfill(service)
    async with factory() as db:
        backfill.request_displayed(OWNER, [await db.get(Conversation, "conversation")])
    assert await backfill.drain() == 0
    assert not await service.generate_icon(conversation_id="conversation", user_email=OWNER)
    llm.generate.assert_not_awaited()


@pytest.mark.asyncio
async def test_manual_icon_is_never_overwritten_by_generation(database):
    _, factory = database
    await seed(factory, icon="lucide:gift", icon_source="manual")
    service, llm, bus = titles(factory, "Trip to Rome\nIcon: plane")
    reconciler = UntitledConversationReconciler(factory, service._guardrails, bus, llm)
    assert await reconciler.reconcile() == 1
    assert await stored(factory) == ("Trip to Rome", "lucide:gift", "manual")
    assert "icon" not in bus.publish.call_args.args[0].data
    # A manual "no icon" is a choice too: backfill leaves it alone.
    await seed(factory, "cleared", title="Budget", icon=None, icon_source="manual")
    assert not await service.generate_icon(conversation_id="cleared", user_email=OWNER)
    assert llm.generate.await_count == 1


@pytest.mark.asyncio
async def test_backfill_generates_from_the_title_once_and_respects_cooldown(database):
    _, factory = database
    await seed(factory, title="Quarterly taxes", title_source="manual")
    service, llm, bus = titles(factory, "calculator")
    backfill = ConversationIconBackfill(service)
    async with factory() as db:
        rows = [await db.get(Conversation, "conversation")]
    backfill.request_displayed(OWNER, rows)
    backfill.request_displayed(OTHER, rows)  # someone else's display queues nothing new
    assert await backfill.drain() == 1
    assert await stored(factory) == ("Quarterly taxes", "lucide:calculator", "cognis")
    prompt = llm.generate.call_args.args[0]
    assert prompt[1] == {"role": "user", "content": "Quarterly taxes"}
    assert llm.generate.call_args.kwargs["max_tokens"] <= 10
    assert bus.publish.call_args.args[0].data == {
        "conversation_id": "conversation",
        "icon": "lucide:calculator",
    }
    # A failed attempt holds the row's claim, so a second display does not call again.
    await seed(factory, "dud", title="Something")
    service_dud, llm_dud, _ = titles(factory, "no-such-icon")
    assert not await service_dud.generate_icon(conversation_id="dud", user_email=OWNER)
    assert not await service_dud.generate_icon(conversation_id="dud", user_email=OWNER)
    assert llm_dud.generate.await_count == 1


@pytest.mark.asyncio
async def test_backfill_pass_is_bounded_and_keeps_the_rest_queued():
    attempted: list[str] = []

    async def generate_icon(*, conversation_id, user_email):
        attempted.append(conversation_id)
        return True

    backfill = ConversationIconBackfill(SimpleNamespace(generate_icon=generate_icon))
    backfill.request(OWNER, [f"c{n}" for n in range(5)])
    assert await backfill.drain(max_attempts=3) == 3
    assert attempted == ["c0", "c1", "c2"]
    assert await backfill.drain(max_attempts=3) == 2
    assert attempted == ["c0", "c1", "c2", "c3", "c4"]


@pytest.mark.asyncio
async def test_backfill_is_capped_per_user_per_hour(database):
    _, factory = database
    for n in range(22):
        await seed(factory, f"c{n:02d}", title=f"Topic {n}")
    await seed(factory, "theirs", title="Their topic", user_email=OTHER)
    service, llm, _ = titles(factory, "rocket")
    results = [
        await service.generate_icon(conversation_id=f"c{n:02d}", user_email=OWNER)
        for n in range(22)
    ]
    assert results == [True] * 20 + [False] * 2
    assert llm.generate.await_count == 20
    # The cap is per user.
    assert await service.generate_icon(conversation_id="theirs", user_email=OTHER)
    # Editing a claimed conversation does not give its call back.
    async with factory() as db:
        row = await db.get(Conversation, "c00")
        apply_manual_title_and_icon(row, title="", set_icon=True, icon=None)
        await db.commit()
    async with factory() as db:
        row = await db.get(Conversation, "c00")
        apply_manual_title_and_icon(row, title="Renamed", set_icon=False, icon=None)
        await db.commit()
    assert not await service.generate_icon(conversation_id="c20", user_email=OWNER)
    assert llm.generate.await_count == 21
    # An hour later the claims age out.
    async with factory() as db:
        await db.execute(
            update(Conversation)
            .where(Conversation.user_email == OWNER)
            .values(icon_claimed_at=datetime.now(UTC) - timedelta(hours=1))
        )
        await db.commit()
    assert await service.generate_icon(conversation_id="c20", user_email=OWNER)


@pytest.mark.asyncio
async def test_backfill_cap_holds_for_invalid_responses_and_concurrent_claims(database):
    engine, factory = database
    for n in range(24):
        await seed(factory, f"c{n:02d}", title=f"Topic {n}")
    service, llm, _ = titles(factory, "not-an-icon")
    calls = [
        service.generate_icon(conversation_id=f"c{n:02d}", user_email=OWNER) for n in range(24)
    ]
    if engine.dialect.name == "postgresql":
        results = await asyncio.gather(*calls)
    else:
        results = [await call for call in calls]
    assert not any(results)
    # Invalid answers still spend the hourly budget, also across racing claims.
    assert llm.generate.await_count == 20


@pytest.mark.asyncio
async def test_manual_clear_wins_over_a_generated_icon_committed_meanwhile(database):
    _, factory = database
    await seed(factory, title="Trip to Rome")
    async with factory() as db:
        row = await db.get(Conversation, "conversation")
        assert row.icon is None
        service, _, _ = titles(factory, "plane")  # icon-only calls answer with a bare name
        assert await service.generate_icon(conversation_id="conversation", user_email=OWNER)
        apply_manual_title_and_icon(row, title=None, set_icon=True, icon=None)
        await db.commit()
    assert await stored(factory) == ("Trip to Rome", None, "manual")


def tool_context(email, conversation_id=None):
    return ToolExecutionContext(
        executor_handle=SimpleNamespace(executor_id="controller"),
        runtime_metadata={
            "user_email": email,
            **({"conversation_id": conversation_id} if conversation_id else {}),
        },
    )


@pytest.mark.asyncio
async def test_conversation_update_tool_owner_only_with_uniform_not_found(database):
    _, factory = database
    await seed(
        factory, title="Old", title_source="cognis", icon="lucide:plane", icon_source="cognis"
    )
    async with factory() as db:
        await db.execute(
            update(User).where(User.email == "viewer@example.com").values(role="viewer")
        )
        await db.commit()
    bus = SimpleNamespace(publish=AsyncMock())
    tool = build_conversation_tool_handlers(factory, None, event_bus=bus)["conversation_update"]

    result = await tool(
        {"title": "Trip plan", "icon": "lucide:map"}, tool_context(OWNER, "conversation")
    )
    assert result["icon"] == "lucide:map" and result["icon_source"] == "manual"
    assert result["title"] == "Trip plan" and result["title_source"] == "manual"
    assert bus.publish.call_args.args[0].data == {
        "conversation_id": "conversation",
        "title": "Trip plan",
        "icon": "lucide:map",
    }
    # A rename alone keeps the icon.
    await tool({"conversation_id": "conversation", "title": "Trip"}, tool_context(OWNER))
    assert await stored(factory) == ("Trip", "lucide:map", "manual")
    assert "icon" not in bus.publish.call_args.args[0].data
    # Clearing the icon tells live clients to drop it.
    await tool({"conversation_id": "conversation", "icon": None}, tool_context(OWNER))
    assert bus.publish.call_args.args[0].data == {
        "conversation_id": "conversation",
        "title": "Trip",
        "icon": None,
    }
    # A null title keeps the title, as in PATCH.
    await tool(
        {"conversation_id": "conversation", "title": None, "icon": "map"}, tool_context(OWNER)
    )
    assert await stored(factory) == ("Trip", "lucide:map", "manual")

    errors = []
    for email, cid in [(OTHER, "conversation"), (OWNER, "missing")]:
        with pytest.raises(ValueError) as caught:
            await tool({"conversation_id": cid, "icon": "rocket"}, tool_context(email))
        errors.append(str(caught.value))
    assert errors == ["Conversation not found", "Conversation not found"]
    with pytest.raises(ValueError, match="may not change"):
        await tool(
            {"conversation_id": "conversation", "icon": "rocket"},
            tool_context("viewer@example.com"),
        )
    with pytest.raises(ValueError, match="Unknown conversation icon"):
        await tool({"conversation_id": "conversation", "icon": "arrow-up"}, tool_context(OWNER))
    assert await stored(factory) == ("Trip", "lucide:map", "manual")


@pytest.mark.asyncio
async def test_icon_bootstrap_and_alembic_roundtrip_keep_existing_rows(database, monkeypatch):
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    from cognis.bootstrap import _ensure_conversation_icon_columns

    engine, factory = database
    await seed(
        factory, title="Existing", title_source="manual", icon="lucide:gift", icon_source="manual"
    )
    migration = import_module("cognis.store.migrations.versions.222_conversation_icons")

    def columns(sync):
        return {col["name"]: col for col in inspect(sync).get_columns("conversations")}

    async with engine.begin() as connection:

        def downgrade_then_bootstrap(sync):
            monkeypatch.setattr(migration, "op", Operations(MigrationContext.configure(sync)))
            migration.downgrade()
            assert not {"icon", "icon_source", "icon_claimed_at"} & set(columns(sync))
            _ensure_conversation_icon_columns(sync)
            _ensure_conversation_icon_columns(sync)
            bootstrapped = columns(sync)
            assert bootstrapped["icon"]["nullable"] and not bootstrapped["icon_source"]["nullable"]
            assert bootstrapped["icon_claimed_at"]["nullable"]
            # Upgrading over bootstrapped columns is a no-op; a full roundtrip works.
            migration.upgrade()
            migration.downgrade()
            migration.upgrade()
            upgraded = columns(sync)
            assert upgraded["icon"]["nullable"] and not upgraded["icon_source"]["nullable"]
            assert upgraded["icon_claimed_at"]["nullable"]

        await connection.run_sync(downgrade_then_bootstrap)
        sources = (
            await connection.execute(text("SELECT title, icon, icon_source FROM conversations"))
        ).all()
    assert [tuple(row) for row in sources] == [("Existing", None, "unset")]
