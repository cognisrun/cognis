"""System notices, Doctor and Fix it under rollback and concurrency, on SQLite and PostgreSQL."""

from __future__ import annotations

import asyncio
import os
import uuid
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import func, select
from sqlalchemy import schema as sa_schema
from sqlalchemy.ext.asyncio import create_async_engine

from cognis.core.doctor import DoctorDependencies, latest_doctor_report, run_doctor
from cognis.core.events import EventBus
from cognis.core.failure_fixes import request_notice_fix
from cognis.core.inbox import (
    InboxService,
    SystemNotice,
    resolve_system_notice,
    stage_system_notice,
)
from cognis.models.config import ProviderHealth
from cognis.models.tool import ExecutorCapabilities, ExecutorHandle
from cognis.store.database import create_engine, create_session_factory
from cognis.store.direct_turns import DirectTurnPayloadV1, DirectTurnStore
from cognis.store.models import Base, DirectTurnRequestRow, InboxNotificationRow, User
from cognis.store.queries import (
    create_agent,
    create_conversation,
    create_executor,
    create_user,
)

OWNER = "owner@example.com"


@pytest_asyncio.fixture(params=["sqlite", "postgres"])
async def factory(request: Any, tmp_path: Any) -> Any:
    schema = None
    admin = None
    if request.param == "postgres":
        url = os.environ.get("COGNIS_TEST_POSTGRES_URL")
        if not url:
            pytest.skip("COGNIS_TEST_POSTGRES_URL is not configured")
        url = url.replace("postgresql://", "postgresql+asyncpg://")
        schema = f"notice_races_{uuid.uuid4().hex}"
        admin = create_async_engine(url)
        async with admin.begin() as connection:
            await connection.execute(sa_schema.CreateSchema(schema))
        engine = create_async_engine(url, connect_args={"server_settings": {"search_path": schema}})
    else:
        # The repository's own SQLite mode: a SELECT does not begin a transaction.
        engine = create_engine(f"sqlite+aiosqlite:///{tmp_path / 'races.db'}")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = create_session_factory(engine)
    async with sessions() as session:
        await create_user(session, email=OWNER, name="Owner", password_hash="x", role="admin")
        await create_agent(
            session, agent_id="atlas", owner_email=OWNER, name="Atlas", status="active"
        )
        await session.commit()
    try:
        yield sessions
    finally:
        await engine.dispose()
        if admin is not None:
            async with admin.begin() as connection:
                await connection.execute(sa_schema.DropSchema(schema, cascade=True))
            await admin.dispose()


def _notice() -> SystemNotice:
    return SystemNotice(
        user_email=OWNER,
        kind="hook.disabled",
        severity="warning",
        dedupe_key="hook:nightly",
        title="A hook was turned off",
        body="The nightly hook failed three times.",
    )


async def _rows(factory: Any) -> list[InboxNotificationRow]:
    async with factory() as session:
        return list((await session.scalars(select(InboxNotificationRow))).all())


async def _stage_and_commit(factory: Any) -> InboxNotificationRow | None:
    async with factory() as session:
        row = await stage_system_notice(session, _notice())
        await session.commit()
        return row


async def _resolve(factory: Any) -> None:
    async with factory() as session:
        await resolve_system_notice(session, user_email=OWNER, dedupe_key="hook:nightly")
        await session.commit()


@pytest.mark.asyncio
async def test_rollback_of_the_callers_transaction_takes_the_notice_with_it(factory: Any) -> None:
    async with factory() as session:
        assert await stage_system_notice(session, _notice()) is not None
        await session.rollback()
    assert await _rows(factory) == []

    assert await _stage_and_commit(factory) is not None
    await _resolve(factory)
    async with factory() as session:
        assert await stage_system_notice(session, _notice()) is not None
        await session.rollback()
    (row,) = await _rows(factory)
    assert row.resolved_at is not None and row.occurrence == 1


@pytest.mark.asyncio
async def test_concurrent_first_notices_and_reopens_count_one_occurrence(factory: Any) -> None:
    first = await asyncio.gather(_stage_and_commit(factory), _stage_and_commit(factory))
    assert sum(row is not None for row in first) == 1
    assert len(await _rows(factory)) == 1

    await _resolve(factory)
    reopened = await asyncio.gather(_stage_and_commit(factory), _stage_and_commit(factory))
    assert sum(row is not None for row in reopened) == 1
    (row,) = await _rows(factory)
    assert (row.occurrence, row.resolved_at) == (2, None)


class _Gate:
    """A self-test that waits until the test lets it answer."""

    def __init__(self, reply: dict[str, Any]) -> None:
        self.reply = reply
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def self_test(self) -> dict[str, Any]:
        self.entered.set()
        await self.release.wait()
        return self.reply


class _Executors:
    def __init__(self, executor_id: str, connection: _Gate) -> None:
        self.handle = ExecutorHandle(
            executor_id=executor_id,
            executor_type="websocket",
            capabilities=ExecutorCapabilities(self_test=True),
        )
        self.connection = connection

    async def list_active(self) -> list[ExecutorHandle]:
        return [self.handle]

    async def get_executor(self, handle: ExecutorHandle) -> _Gate:
        return self.connection


class _Healthy:
    async def health(self) -> ProviderHealth:
        return ProviderHealth(name="intaris", status="healthy")


class _NoExecutors:
    async def list_active(self) -> list[ExecutorHandle]:
        return []


class _NoModels:
    """An instance without model grades."""

    async def resolve_model_target(self, model: str, **kwargs: Any) -> tuple[str, str]:
        raise ValueError("not configured")


def _deps(factory: Any, executors: Any, guardrails: Any = None) -> DoctorDependencies:
    return DoctorDependencies(
        session_factory=factory,
        providers=SimpleNamespace(
            guardrails=guardrails or _Healthy(), memory=None, executor=executors, llm=_NoModels()
        ),
        inbox=InboxService(factory, EventBus()),
        mnemory_configured=False,
    )


def _reply(browser: str) -> dict[str, Any]:
    browser_check = {"status": browser}
    if browser == "failed":
        browser_check["code"] = "browser_check_failed"
    return {"command": {"status": "passed", "latency_ms": 3}, "browser": browser_check}


@pytest.mark.asyncio
async def test_an_older_doctor_run_that_ends_last_writes_nothing(factory: Any) -> None:
    async with factory() as session:
        row = await create_executor(
            session,
            executor_id="exec-laptop",
            name="Laptop",
            owner_email=OWNER,
            executor_type="websocket",
        )
        row.last_observed_at = datetime.now(UTC)
        await session.commit()
    older, newer = _Gate(_reply("failed")), _Gate(_reply("passed"))

    # Both are first runs: no report row exists yet.
    first = asyncio.create_task(
        run_doctor(_deps(factory, _Executors("exec-laptop", older)), user_email=OWNER)
    )
    await older.entered.wait()
    second = asyncio.create_task(
        run_doctor(_deps(factory, _Executors("exec-laptop", newer)), user_email=OWNER)
    )
    await newer.entered.wait()
    newer.release.set()
    latest = await second
    older.release.set()
    stale = await first

    stored = await latest_doctor_report(factory, OWNER)
    assert stored is not None and stored.run_id == latest.run_id
    assert stale.status == "failed"
    assert all(check.notification_id is None for check in stale.checks)
    assert await _rows(factory) == []


class _DownWhileGated:
    """Intaris reports a problem once the test lets the check answer."""

    def __init__(self) -> None:
        self.entered = asyncio.Event()
        self.release = asyncio.Event()

    async def health(self) -> ProviderHealth:
        self.entered.set()
        await self.release.wait()
        return ProviderHealth(name="intaris", status="unhealthy")


@pytest.mark.asyncio
async def test_an_admin_demoted_during_a_run_gets_no_admin_notice_or_link(factory: Any) -> None:
    intaris = _DownWhileGated()
    run = asyncio.create_task(
        run_doctor(_deps(factory, _NoExecutors(), guardrails=intaris), user_email=OWNER)
    )
    await intaris.entered.wait()
    async with factory() as session:
        user = await session.get(User, OWNER)
        assert user is not None
        user.role = "user"
        await session.commit()
    intaris.release.set()
    report = await run

    (service,) = [check for check in report.checks if check.group != "models"]
    assert (service.check_id, service.status) == ("service.intaris", "failed")
    assert service.notification_id is None
    assert await _rows(factory) == []
    stored = await latest_doctor_report(factory, OWNER)
    assert stored is not None and all(check.notification_id is None for check in stored.checks)


class _Admission:
    def __init__(self, factory: Any) -> None:
        self.store = DirectTurnStore(factory)
        self.created = 0

    async def submit_turn(self, conversation_id: str, content: str, **kwargs: Any) -> None:
        admission = await self.store.admit(
            conversation_id=conversation_id,
            session_id=None,
            agent_id="atlas",
            user_id=kwargs["user_email"],
            idempotency_scope=kwargs["idempotency_scope"],
            idempotency_key=kwargs["idempotency_key"],
            payload=DirectTurnPayloadV1(content=content).model_dump(mode="json"),
            transaction_participant=kwargs.get("admission_transaction_participant"),
        )
        self.created += admission.created


@pytest.mark.asyncio
@pytest.mark.parametrize("bodies", [("Fix it", "Fix it"), ("Fix it", "Please fix it")])
async def test_concurrent_fix_it_requests_return_the_one_admitted_turn(
    factory: Any, bodies: tuple[str, str]
) -> None:
    async with factory() as session:
        chat = await create_conversation(
            session, OWNER, "atlas", "web", context_data={"kind": "agent_direct"}
        )
        await session.commit()
    row = await _stage_and_commit(factory)
    assert row is not None
    admission = _Admission(factory)

    async def main_chat(user_email: str, agent_id: str) -> str:
        return str(chat.conversation_id)

    async def ask(body: str) -> Any:
        return await request_notice_fix(
            factory,
            admission,  # type: ignore[arg-type]
            user_email=OWNER,
            notification_id=row.notification_id,
            occurrence=1,
            body=body,
            main_chat=main_chat,
        )

    results = await asyncio.gather(*(ask(body) for body in bodies))

    assert [result.state for result in results] == ["working", "working"]
    assert admission.created == 1
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(DirectTurnRequestRow)) == 1


class _FullQueue(_Admission):
    """The scheduler's queue limit, checked before the idempotent admission.

    Like ``TurnScheduler.submit_turn`` with no queued messages allowed: a request for a
    conversation that already has a pending turn gets ``queue_full``, also when it is a
    duplicate of that turn. Both requests arrive before either is admitted.
    """

    def __init__(self, factory: Any) -> None:
        super().__init__(factory)
        self.factory = factory
        self.arrived = 0
        self.both_arrived = asyncio.Event()
        self.serial = asyncio.Lock()

    async def submit_turn(self, conversation_id: str, content: str, **kwargs: Any) -> Any:
        self.arrived += 1
        if self.arrived == 2:
            self.both_arrived.set()
        await self.both_arrived.wait()
        async with self.serial:
            async with self.factory() as session:
                pending = await session.scalar(
                    select(func.count())
                    .select_from(DirectTurnRequestRow)
                    .where(DirectTurnRequestRow.conversation_id == conversation_id)
                )
            if pending:
                return SimpleNamespace(code="queue_full", message="Message queue is full.")
            await super().submit_turn(conversation_id, content, **kwargs)
            return None


@pytest.mark.asyncio
async def test_a_duplicate_refused_by_the_queue_limit_reports_the_admitted_turn(
    factory: Any,
) -> None:
    async with factory() as session:
        chat = await create_conversation(
            session, OWNER, "atlas", "web", context_data={"kind": "agent_direct"}
        )
        await session.commit()
    row = await _stage_and_commit(factory)
    assert row is not None
    scheduler = _FullQueue(factory)

    async def main_chat(user_email: str, agent_id: str) -> str:
        return str(chat.conversation_id)

    async def ask() -> Any:
        return await request_notice_fix(
            factory,
            scheduler,  # type: ignore[arg-type]
            user_email=OWNER,
            notification_id=row.notification_id,
            occurrence=1,
            body="Fix it",
            main_chat=main_chat,
        )

    results = await asyncio.wait_for(asyncio.gather(ask(), ask()), 30)

    assert scheduler.created == 1
    assert [(r.agent_id, r.conversation_id, r.state) for r in results] == [
        ("atlas", chat.conversation_id, "working")
    ] * 2
