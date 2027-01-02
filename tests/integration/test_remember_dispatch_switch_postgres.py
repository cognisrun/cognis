"""PostgreSQL ordering of a queued remember against a memory backend switch.

A switch that commits before the dispatch fence vetoes the item; an item the
fence committed as ``dispatching`` first is still sent, and the switch waits for
that commit instead of slipping between the check and the write.
"""

from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest
import pytest_asyncio
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from cognis.core.remember_queue import RememberRetryQueue
from cognis.store.database import create_session_factory
from cognis.store.models import Agent, Base, RememberQueueRow, User
from cognis.store.queries import create_conversation, create_session


class _Worker:
    def __init__(self) -> None:
        self.calls = 0

    async def remember(self, **_kwargs: object) -> None:
        self.calls += 1


class _EventReader:
    async def read_events(self, **_kwargs: object) -> object:
        return type(
            "EventRead",
            (),
            {
                "events": [
                    {
                        "seq": 1,
                        "type": "user_message",
                        "data": {"content": "hi", "attachments": []},
                    },
                    {
                        "seq": 2,
                        "type": "assistant_message",
                        "data": {"content": "done", "attachments": []},
                    },
                ]
            },
        )()


@pytest_asyncio.fixture
async def engine() -> AsyncIterator[AsyncEngine]:
    url = os.getenv("COGNIS_TEST_POSTGRES_URL")
    if not url:
        pytest.skip("COGNIS_TEST_POSTGRES_URL is not configured")
    url = url.replace("postgresql://", "postgresql+asyncpg://", 1)
    schema = f"remember_switch_{uuid.uuid4().hex[:12]}"
    admin = create_async_engine(url)
    async with admin.begin() as connection:
        await connection.execute(sa.text(f'CREATE SCHEMA "{schema}"'))
    engine = create_async_engine(
        url, connect_args={"server_settings": {"search_path": schema, "timezone": "UTC"}}
    )
    try:
        async with engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        yield engine
    finally:
        await engine.dispose()
        async with admin.begin() as connection:
            await connection.execute(sa.text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        await admin.dispose()


async def _claimed_item(
    engine: AsyncEngine,
    *,
    options: dict[str, Any] | None = None,
    extraction_available: Any = None,
) -> tuple[RememberRetryQueue, _Worker, Any, Any]:
    factory = create_session_factory(engine)
    async with factory() as session:
        session.add(User(email="user@example.com", password_hash="x", role="user"))
        await session.flush()
        session.add(
            Agent(
                agent_id="agent-1",
                owner_email="user@example.com",
                name="Remembering agent",
                capabilities={
                    "memory_backend": "mnemory",
                    "memory_backend_options": options or {},
                },
            )
        )
        await session.flush()
        await create_conversation(
            session,
            user_email="user@example.com",
            agent_id="agent-1",
            context_type="chat",
            conversation_id="conv-1",
        )
        await create_session(
            session,
            conversation_id="conv-1",
            user_email="user@example.com",
            agent_id="agent-1",
            session_id="sess-1",
            intaris_session_id="intaris-1",
            mnemory_session_id="s1",
        )
        await session.commit()
    worker = _Worker()
    queue = RememberRetryQueue(
        worker,
        session_factory=factory,
        event_reader=_EventReader(),
        extraction_available=extraction_available,
    )
    await queue.enqueue(
        {
            "session_id": "s1",
            "cognis_session_id": "sess-1",
            "intaris_session_id": "intaris-1",
            "user_email": "user@example.com",
            "agent_id": "agent-1",
            "agent_owner_email": "user@example.com",
            "user_event_seq": 1,
            "assistant_event_seq": 2,
        }
    )
    claimed = await queue._claim_due_durable_items(1)
    assert len(claimed) == 1
    return queue, worker, factory, claimed[0]


async def _switch_to_no_memory(session: Any) -> None:
    agent = await session.get(Agent, "agent-1")
    agent.capabilities = {**agent.capabilities, "memory_backend": "none"}
    await session.flush()


async def _remaining_rows(factory: Any) -> list[str]:
    async with factory() as session:
        return list((await session.scalars(sa.select(RememberQueueRow.status))).all())


async def _no_memory_model() -> bool:
    return False


@pytest.mark.asyncio
async def test_a_verbatim_agent_never_sends_a_queued_remember(engine) -> None:
    # The agent now writes memories as written, which never remembers turns.
    queue, worker, factory, item = await _claimed_item(engine, options={"write": "verbatim"})
    await asyncio.wait_for(queue._process(item, asyncio.Semaphore(1)), 10)
    assert worker.calls == 0
    assert await _remaining_rows(factory) == []


@pytest.mark.asyncio
async def test_a_queued_remember_waits_for_extraction_to_come_back(engine) -> None:
    model = {"available": False}

    async def extraction_available() -> bool:
        return model["available"]

    queue, worker, factory, item = await _claimed_item(
        engine, options={"write": "auto"}, extraction_available=extraction_available
    )
    # Mnemory's extraction route lost its model after the turn queued the item.
    await asyncio.wait_for(queue._process(item, asyncio.Semaphore(1)), 10)
    assert worker.calls == 0
    assert await _remaining_rows(factory) == ["pending"]
    async with factory() as session:
        (row,) = (await session.scalars(sa.select(RememberQueueRow))).all()
        assert row.attempts == 0
        # Due now rather than after the wait.
        row.next_retry_at = row.created_at
        await session.commit()

    model["available"] = True
    (again,) = await queue._claim_due_durable_items(1)
    await asyncio.wait_for(queue._process(again, asyncio.Semaphore(1)), 10)
    assert worker.calls == 1
    assert "pending" not in await _remaining_rows(factory)


@pytest.mark.asyncio
async def test_an_agent_without_the_write_option_sends_without_a_cognis_route(engine) -> None:
    # Mnemory may extract with a model of its own.
    queue, worker, factory, item = await _claimed_item(
        engine, extraction_available=_no_memory_model
    )
    await asyncio.wait_for(queue._process(item, asyncio.Semaphore(1)), 10)
    assert worker.calls == 1


@pytest.mark.asyncio
async def test_switch_committed_while_the_fence_waits_vetoes_the_item(engine) -> None:
    queue, worker, factory, item = await _claimed_item(engine)

    async with factory() as switch:
        # The switch holds the agent row; the fence must wait for its outcome.
        await _switch_to_no_memory(switch)
        processing = asyncio.create_task(queue._process(item, asyncio.Semaphore(1)))
        await asyncio.sleep(0.5)
        assert not processing.done()
        assert worker.calls == 0
        await switch.commit()
    await asyncio.wait_for(processing, 10)

    assert worker.calls == 0
    assert await _remaining_rows(factory) == []


@pytest.mark.asyncio
async def test_switch_waits_for_an_item_the_fence_already_checked(engine, monkeypatch) -> None:
    queue, worker, factory, item = await _claimed_item(engine)
    checked = asyncio.Event()
    release = asyncio.Event()
    check = queue._memory_veto_in

    async def check_then_pause(session: Any, payload: dict[str, Any], **kwargs: Any) -> bool:
        vetoed = await check(session, payload, **kwargs)
        if kwargs.get("lock"):
            checked.set()
            await release.wait()
        return vetoed

    monkeypatch.setattr(queue, "_memory_veto_in", check_then_pause)
    processing = asyncio.create_task(queue._process(item, asyncio.Semaphore(1)))
    await asyncio.wait_for(checked.wait(), 10)

    async with factory() as switch:
        switching = asyncio.create_task(_switch_to_no_memory(switch))
        await asyncio.sleep(0.5)
        # The fence holds the rows until `dispatching` commits.
        assert not switching.done()
        release.set()
        await asyncio.wait_for(processing, 10)
        await asyncio.wait_for(switching, 10)
        await switch.commit()

    # Committed as dispatching before the switch: it is still sent, once.
    assert worker.calls == 1
