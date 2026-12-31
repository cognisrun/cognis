"""Events between instances: the outbox, the intake, and the workers behind them.

Other instances are scripted functions; everything else is real, on both databases.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections import Counter
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select, text, update

from cognis.core.cluster_signals import ClusterSignalService
from cognis.core.events import EventBus
from cognis.core.federation.events import EventKind, FederationEvent, ResourceType
from cognis.core.federation.identity import InstanceOrigin
from cognis.core.federation.intake import IntakeStore, RemoteChange
from cognis.core.federation.management import FederationManagement
from cognis.core.federation.outbox import OutboundEvent, enqueue_events
from cognis.core.federation.transport import FederationUnreachableError
from cognis.core.maintenance_lease import run_periodic_maintenance
from cognis.core.settings_management import SettingsManagement
from cognis.store.coordination import DatabaseLeaseStore
from cognis.store.federation_models import (
    FederationInboundSyncRow,
    FederationInstanceRow,
    FederationOutboxRow,
)
from cognis.store.models import CoordinationLeaseRow
from tests.unit.federation_env import (
    ALICE,
    A,
    B,
    C,
    Call,
    Clock,
    Cluster,
    Network,
    Replica,
    accepts,
    add_person,
    answer,
    config,
    database,
    unreachable,
)

both_databases = pytest.mark.parametrize("backend", ["sqlite", "postgres"])


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    return Clock(monkeypatch)


@pytest.fixture
def backend() -> str:
    """Two controllers can share only PostgreSQL. Other tests choose with a parameter."""
    return "postgres"


@pytest.fixture
async def cluster(
    backend: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clock: Clock
) -> AsyncIterator[Cluster]:
    async with database(backend, tmp_path) as db:
        opened = Cluster(db, config(monkeypatch, tmp_path), Network(), monkeypatch)
        yield opened
        await opened.close()


async def eventually(condition: Callable[[], Any], *, seconds: float = 10) -> None:
    async with asyncio.timeout(seconds):
        while not condition():
            await asyncio.sleep(0.01)


@asynccontextmanager
async def running(worker: Any) -> AsyncIterator[asyncio.Task[None]]:
    task = asyncio.create_task(worker.run())
    try:
        yield task
        assert not task.done()
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


async def settle(worker: Any) -> None:
    """Run a worker, or a processor with several, until nothing is due any more."""
    parts = getattr(worker, "workers", (worker,))
    async with running(worker):
        idle = 0
        async with asyncio.timeout(15):
            while idle < 3:
                await asyncio.sleep(0.05)
                busy = any(
                    task.get_name().startswith("federation-job:") for task in asyncio.all_tasks()
                )
                due = [instance for part in parts for instance in await part._due()]
                idle = 0 if busy or due else idle + 1


def changed(
    instance_id: str, resource_id: str, version: int, *, recipient: str = "bob"
) -> OutboundEvent:
    return OutboundEvent(
        instance_id=instance_id,
        kind=EventKind.RESOURCE_UPDATED,
        resource_type=ResourceType.GRANT,
        resource_id=resource_id,
        recipient=recipient,
        version=version,
    )


async def enqueue(replica: Replica, *events: OutboundEvent) -> None:
    async with replica.factory() as session:
        await enqueue_events(session, events)
        await session.commit()


# --- Outbox ---


@both_databases
async def test_an_event_is_written_with_the_change_and_delivered_once(cluster: Cluster) -> None:
    here = await cluster.replica()
    ids = await here.know(A, B)
    async with here.factory() as session:
        await enqueue_events(session, [changed(ids[A], "lost", 1)])
        await session.rollback()
    await enqueue(here, changed(ids[A], "g-1", 7), changed(ids[B], "g-2", 1))
    await settle(here.runtime.outbox_worker)
    calls = {call.origin: call for call in cluster.network.calls}
    assert len(cluster.network.calls) == 2
    call = calls[A]
    assert (call.method, call.target, call.subject) == ("POST", "/federation/v1/events", "instance")
    assert len(call.body.pop("event_id")) == 32
    assert call.body == {
        "kind": "resource.updated",
        "resource_type": "grant",
        "resource_id": "g-1",
        "recipient": "bob",
        "version": 7,
    }
    assert await here.count(FederationOutboxRow) == 0


@both_databases
async def test_workers_wake_after_the_commit_and_not_before(cluster: Cluster) -> None:
    here = await cluster.replica(interval_seconds=3600)
    ids = await here.know(A)
    async with running(here.runtime.outbox_worker):
        await asyncio.sleep(0.3)  # The first look is over; only a wake-up starts another.
        async with here.factory() as session:
            async with session.begin_nested():
                await enqueue_events(session, [changed(ids[A], "g-1", 1)])
            await asyncio.sleep(0.3)
            assert cluster.network.calls == []
            await session.commit()
        await eventually(lambda: cluster.network.events() == [("g-1", 1)], seconds=5)


@both_databases
async def test_only_the_newest_event_of_a_resource_is_delivered(cluster: Cluster) -> None:
    here = await cluster.replica()
    ids = await here.know(A, B)
    await enqueue(here, changed(ids[A], "g-1", 1), changed(ids[A], "g-2", 1))
    await enqueue(here, changed(ids[A], "g-1", 3))
    await enqueue(here, changed(ids[A], "g-1", 2), changed(ids[B], "g-1", 1))
    await settle(here.runtime.outbox_worker)
    assert sorted(cluster.network.events(A)) == [("g-1", 3), ("g-2", 1)]
    assert cluster.network.events(B) == [("g-1", 1)]


@both_databases
async def test_a_change_during_a_delivery_is_delivered_too(cluster: Cluster) -> None:
    here = await cluster.replica()
    ids = await here.know(A)

    async def changes_meanwhile(call: Call) -> Any:
        if call.body["version"] == 1:
            await enqueue(here, changed(ids[A], "g-1", 2))
        return await accepts(call)

    cluster.network.instances[A] = changes_meanwhile
    await enqueue(here, changed(ids[A], "g-1", 1))
    await settle(here.runtime.outbox_worker)
    assert cluster.network.events() == [("g-1", 1), ("g-1", 2)]
    assert await here.count(FederationOutboxRow) == 0


@both_databases
async def test_an_instance_that_fails_is_tried_again_ever_later(
    cluster: Cluster, clock: Clock
) -> None:
    here = await cluster.replica()
    ids = await here.know(A)
    cluster.network.instances[A] = unreachable
    await enqueue(here, changed(ids[A], "g-1", 1), changed(ids[A], "g-2", 1))
    waits = []
    for _ in range(11):
        before = len(cluster.network.calls)
        await settle(here.runtime.outbox_worker)
        # One attempt for the instance, not one for every event.
        assert len(cluster.network.calls) == before + 1
        [row] = await here.rows(FederationInstanceRow)
        assert row.outbox_retry_at is not None
        wait = row.outbox_retry_at.replace(tzinfo=clock.now.tzinfo) - clock.now
        waits.append(wait // timedelta(minutes=1))
        clock.advance(seconds=wait.total_seconds())
    assert waits == [1, 2, 4, 8, 16, 32, 64, 128, 256, 360, 360]
    assert (row.last_error, row.outbox_failures, row.intake_failures) == ("unreachable", 11, 0)

    cluster.network.instances[A] = accepts
    await settle(here.runtime.outbox_worker)
    assert await here.count(FederationOutboxRow) == 0
    [row] = await here.rows(FederationInstanceRow)
    assert (row.outbox_failures, row.outbox_retry_at) == (0, None)


@both_databases
# A success other than 202 comes from a proxy, for example its maintenance page.
@pytest.mark.parametrize("status", [200, 204, 302, 400, 401, 404, 429, 500])
async def test_an_event_stays_until_the_instance_accepts_it(cluster: Cluster, status: int) -> None:
    here = await cluster.replica()
    ids = await here.know(A)

    async def refuses(call: Call) -> Any:
        return answer(status, b"<html>from a proxy</html>")

    cluster.network.instances[A] = refuses
    await enqueue(here, changed(ids[A], "g-1", 1))
    await settle(here.runtime.outbox_worker)
    assert len(cluster.network.calls) == 1
    assert await here.count(FederationOutboxRow) == 1
    [row] = await here.rows(FederationInstanceRow)
    assert row.last_error == f"http_{status}"


@both_databases
async def test_an_event_the_other_side_will_never_accept_does_not_block_the_rest(
    cluster: Cluster,
) -> None:
    here = await cluster.replica()
    ids = await here.know(A)

    async def knows_no_g1(call: Call) -> Any:
        if call.body["resource_id"] == "g-1":
            return answer(400, {"error": {"code": "invalid_event", "message": "no"}})
        return await accepts(call)

    cluster.network.instances[A] = knows_no_g1
    await enqueue(here, changed(ids[A], "g-1", 1))
    await enqueue(here, changed(ids[A], "g-2", 1))
    await settle(here.runtime.outbox_worker)
    assert sorted(cluster.network.events()) == [("g-1", 1), ("g-2", 1)]
    assert await here.count(FederationOutboxRow) == 0


async def keep_failing(replica: Replica, clock: Clock, **delta: float) -> None:
    """Let time pass in which the worker tried again whenever it was due."""
    clock.advance(**delta)
    async with replica.factory() as session:
        await session.execute(update(FederationInstanceRow).values(outbox_retry_at=clock.now))
        await session.commit()


async def waiting(replica: Replica) -> list[str]:
    return sorted(row.resource_id for row in await replica.rows(FederationOutboxRow))


@both_databases
async def test_old_events_are_given_up_when_the_instance_failed_for_two_weeks(
    cluster: Cluster, clock: Clock
) -> None:
    here = await cluster.replica()
    ids = await here.know(A)
    cluster.network.instances[A] = unreachable
    await enqueue(here, changed(ids[A], "old-1", 1), changed(ids[A], "old-2", 1))
    await settle(here.runtime.outbox_worker)
    await keep_failing(here, clock, days=14)
    await settle(here.runtime.outbox_worker)
    assert await waiting(here) == ["old-1", "old-2"]
    await enqueue(here, changed(ids[A], "new", 1))
    await keep_failing(here, clock, hours=1)
    await settle(here.runtime.outbox_worker)
    assert await waiting(here) == ["new"]


@both_databases
@pytest.mark.parametrize("retried", [False, True], ids=["by itself", "by an administrator"])
async def test_a_pause_does_not_count_as_failing(
    cluster: Cluster, clock: Clock, retried: bool
) -> None:
    here = await cluster.replica()
    ids = await here.know(A)
    cluster.network.instances[A] = unreachable
    names = ["g-1", "g-2", "g-3"]
    await enqueue(here, *(changed(ids[A], name, 1) for name in names))
    # It fails once, and then A is blocked for longer than an event lives.
    await settle(here.runtime.outbox_worker)
    await here.set("blocked_instances", [A])
    clock.advance(days=40)
    await settle(here.runtime.outbox_worker)
    await here.set("blocked_instances", [])
    if retried:
        settings = SettingsManagement(here.factory, asyncio.Lock(), AsyncMock())
        management = FederationManagement(here.factory, here.service.policy, settings)
        await management.retry_delivery(A)
    for _ in range(3):
        await settle(here.runtime.outbox_worker)
        assert await waiting(here) == names
        await keep_failing(here, clock, days=4)
    cluster.network.instances[A] = accepts
    cluster.network.calls.clear()
    await settle(here.runtime.outbox_worker)
    assert sorted(cluster.network.events()) == [(name, 1) for name in names]


@both_databases
async def test_an_event_that_only_fails_itself_is_given_up_too(
    cluster: Cluster, clock: Clock
) -> None:
    here = await cluster.replica()
    ids = await here.know(A)

    async def has_no_room(call: Call) -> Any:
        return answer(429) if call.body["resource_id"] == "bad" else await accepts(call)

    cluster.network.instances[A] = has_no_room
    await enqueue(here, changed(ids[A], "bad", 1))
    clock.advance(days=15)
    for attempt in range(1, 11):
        assert "bad" in await waiting(here), attempt
        # Each success of another event ends the instance's run of failures.
        await enqueue(here, changed(ids[A], "good", attempt))
        await keep_failing(here, clock, minutes=1)
        await settle(here.runtime.outbox_worker)
    assert await waiting(here) == []
    assert ("good", 10) in cluster.network.events()


@both_databases
async def test_policy_changes_apply_to_the_next_delivery(cluster: Cluster, clock: Clock) -> None:
    here = await cluster.replica()
    ids = await here.know(A, B)

    async def sent_with(**settings: Any) -> list[tuple[InstanceOrigin, str]]:
        for key, value in {
            "mode": "open",
            "trusted_instances": [],
            "blocked_instances": [],
            **settings,
        }.items():
            await here.set(key, value)
        cluster.network.calls.clear()
        await settle(here.runtime.outbox_worker)
        return sorted((call.origin, call.body["resource_id"]) for call in cluster.network.calls)

    await enqueue(here, changed(ids[A], "g-1", 1), changed(ids[B], "g-1", 1))
    assert await sent_with(mode="off", trusted_instances=[A]) == []
    assert await sent_with(mode="allowlist") == []
    # Events outlive a pause, however long.
    clock.advance(days=40)
    assert await sent_with(blocked_instances=[A]) == [(B, "g-1")]
    assert await sent_with(mode="allowlist", trusted_instances=[A], blocked_instances=[A]) == []
    assert await sent_with(mode="allowlist", trusted_instances=[A]) == [(A, "g-1")]
    assert await here.count(FederationOutboxRow) == 0


@both_databases
async def test_a_block_stops_a_delivery_run_that_already_started(cluster: Cluster) -> None:
    here = await cluster.replica()
    ids = await here.know(A)

    async def is_blocked_meanwhile(call: Call) -> Any:
        await here.set("blocked_instances", [A])
        return await accepts(call)

    cluster.network.instances[A] = is_blocked_meanwhile
    await enqueue(here, *(changed(ids[A], f"g-{number}", 1) for number in range(5)))
    await settle(here.runtime.outbox_worker)
    assert len(cluster.network.calls) == 1
    assert await here.count(FederationOutboxRow) == 4


# --- Isolation between instances ---


@both_databases
async def test_a_dead_instance_does_not_delay_others(cluster: Cluster) -> None:
    here = await cluster.replica(concurrency=2)
    ids = await here.know(A, B)
    hangs = asyncio.Event()
    at_once = 0

    async def dead(call: Call) -> Any:
        nonlocal at_once
        at_once += 1
        try:
            await hangs.wait()
        finally:
            at_once -= 1
        raise FederationUnreachableError

    cluster.network.instances[A] = dead
    await enqueue(here, *(changed(ids[A], f"g-{number}", 1) for number in range(3)))
    async with running(here.runtime.outbox_worker):
        await eventually(lambda: at_once == 1)
        for version in range(1, 4):
            await enqueue(here, changed(ids[B], "g-1", version))
            await eventually(
                lambda version=version: ("g-1", version) in cluster.network.events(B), seconds=3
            )
        # At most one request at a time to one instance.
        assert at_once == 1


@both_databases
async def test_a_slow_instance_with_many_events_shares_the_last_place(cluster: Cluster) -> None:
    here = await cluster.replica(concurrency=1, turn_seconds=0)
    ids = await here.know(A, B, C)
    await enqueue(here, *(changed(ids[A], f"g-{number}", 1) for number in range(6)))
    await enqueue(here, changed(ids[B], "g-1", 1), changed(ids[C], "g-1", 1))
    await settle(here.runtime.outbox_worker)
    origins = [call.origin for call in cluster.network.calls]
    assert len(origins) == 8
    assert {B, C} <= set(origins[:3])


@both_databases
async def test_a_defect_for_one_instance_does_not_stop_the_others(
    cluster: Cluster, clock: Clock, caplog: pytest.LogCaptureFixture
) -> None:
    here = await cluster.replica()
    ids = await here.know(A, B)

    async def breaks(call: Call) -> Any:
        raise RuntimeError("secret content")

    cluster.network.instances[A] = breaks
    await enqueue(here, changed(ids[A], "g-1", 1), changed(ids[B], "g-1", 1))
    with caplog.at_level(logging.INFO):
        await settle(here.runtime.outbox_worker)
    assert cluster.network.events(B) == [("g-1", 1)]
    assert await here.count(FederationOutboxRow) == 1
    [logged] = [entry for entry in caplog.records if entry.levelno >= logging.ERROR]
    assert logged.extra_data["error"] == "RuntimeError"
    assert "secret content" not in caplog.text + str(logged.extra_data)


@both_databases
async def test_no_database_connection_is_held_during_a_request(cluster: Cluster) -> None:
    here = await cluster.replica()
    ids = await here.know(A)
    await add_person(here.factory, ALICE, "alice")
    held = []

    async def looks(call: Call) -> Any:
        held.append(here.holds_connection())
        return await accepts(call) if call.method == "POST" else answer(200, metadata())

    async def handle(change: RemoteChange) -> None:
        held.append(here.holds_connection())

    cluster.network.instances[A] = looks
    here.service.handle_changes(ResourceType.GRANT, handle)
    await enqueue(here, changed(ids[A], "g-1", 1))
    await settle(here.runtime.outbox_worker)
    await here.service.intake.accept(A, event("g-1", 1))
    await settle(here.runtime.intake)
    assert held == [False, False, False]
    async with here.factory() as session:
        await session.execute(select(FederationInstanceRow))
        assert here.holds_connection()


# --- Intake ---


def event(resource_id: str, version: int, *, recipient: str | None = "alice") -> FederationEvent:
    profile = recipient is None
    return FederationEvent.model_validate(
        {
            "event_id": "0123456789abcdef",
            "kind": "profile.updated" if profile else "resource.updated",
            "resource_type": "profile" if profile else "grant",
            "resource_id": resource_id,
            "recipient": recipient,
            "version": version,
        }
    )


def metadata(version: int = 1, **overrides: Any) -> dict[str, Any]:
    return {
        "status": "active",
        "version": version,
        "kind": "document",
        "title": "Trip plan",
        "owner_handle": "@bob@a.example.org",
        "owner_name": "Bob Example",
        "capabilities": ["comment"],
        **overrides,
    }


class Owner:
    """An instance that answers questions about its resources."""

    def __init__(self) -> None:
        self.version = 1
        self.response: Any = None

    async def __call__(self, call: Call) -> Any:
        return self.response or answer(200, metadata(self.version))


@both_databases
async def test_events_of_one_resource_wait_as_one_row(cluster: Cluster) -> None:
    here = await cluster.replica()
    await here.know(A, B)
    for origin, resource_id, version in (
        (A, "g-1", 2),
        (A, "g-1", 5),
        (A, "g-1", 3),
        (A, "g-1", 5),
        (A, "g-2", 1),
        (B, "g-1", 1),
    ):
        assert await here.service.intake.accept(origin, event(resource_id, version))
    waiting = await here.rows(FederationInboundSyncRow)
    assert sorted((row.resource_id, row.version) for row in waiting) == [
        ("g-1", 1),
        ("g-1", 5),
        ("g-2", 1),
    ]


@both_databases
async def test_one_instance_can_make_only_so_many_rows_wait(cluster: Cluster) -> None:
    here = await cluster.replica()
    await here.know(A, B)
    intake = IntakeStore(here.factory, max_rows_per_instance=2)
    assert await intake.accept(A, event("g-1", 1))
    assert await intake.accept(A, event("g-2", 1))
    assert not await intake.accept(A, event("g-3", 1))
    # A newer version of a waiting resource needs no room, and others have their own.
    assert await intake.accept(A, event("g-1", 2))
    assert await intake.accept(B, event("g-3", 1))
    # An instance that is not stored, because the table is full, has to come back later.
    assert not await intake.accept(C, event("g-1", 1))


async def test_the_limit_holds_when_replicas_accept_at_once(cluster: Cluster) -> None:
    replicas = [await cluster.replica() for _ in range(2)]
    await replicas[0].know(A)
    stores = [IntakeStore(replica.factory, max_rows_per_instance=5) for replica in replicas]
    accepted = await asyncio.gather(
        *(stores[number % 2].accept(A, event(f"g-{number}", 1)) for number in range(20))
    )
    assert sum(accepted) == 5
    assert await replicas[0].count(FederationInboundSyncRow) == 5


@both_databases
async def test_a_change_is_read_as_its_recipient_and_handed_to_the_handler(
    cluster: Cluster,
) -> None:
    here = await cluster.replica()
    await here.know(A)
    await add_person(here.factory, ALICE, "alice")
    cluster.network.instances[A] = Owner()
    changes: list[RemoteChange] = []

    async def handle(change: RemoteChange) -> None:
        changes.append(change)

    here.service.handle_changes(ResourceType.GRANT, handle)
    await here.service.intake.accept(A, event("g-1", 1))
    await settle(here.runtime.intake)
    [call] = cluster.network.calls
    assert (call.method, call.target) == ("GET", "/federation/v1/resources/grant/g-1")
    assert call.subject == "@alice@here.example.org"
    [change] = changes
    assert (change.origin, change.resource_id, change.version) == (A, "g-1", 1)
    assert change.recipient_email == ALICE
    assert change.resource is not None
    assert change.resource.model_dump(mode="json", exclude_none=True) == metadata()
    assert await here.count(FederationInboundSyncRow) == 0


@both_databases
async def test_an_event_that_arrives_during_the_work_is_handled_too(cluster: Cluster) -> None:
    here = await cluster.replica()
    await here.know(A)
    await add_person(here.factory, ALICE, "alice")
    owner = cluster.network.instances[A] = Owner()
    versions = []

    async def handle(change: RemoteChange) -> None:
        assert change.resource is not None
        versions.append(change.resource.version)
        if change.version == 1:
            owner.version = 2
            await here.service.intake.accept(A, event("g-1", 2))

    here.service.handle_changes(ResourceType.GRANT, handle)
    await here.service.intake.accept(A, event("g-1", 1))
    await settle(here.runtime.intake)
    assert versions == [1, 2]
    assert await here.count(FederationInboundSyncRow) == 0


@both_databases
async def test_a_sender_cannot_tell_whether_a_person_exists(cluster: Cluster) -> None:
    here = await cluster.replica()
    await here.know(A)
    await add_person(here.factory, ALICE, "alice")
    await add_person(here.factory, "carol@example.com", "carol", is_active=False)
    await add_person(here.factory, "system@example.com", "robot", role="system")
    handled = []
    may_end = asyncio.Event()

    async def handle(change: RemoteChange) -> None:
        await may_end.wait()
        handled.append(change.recipient_email)

    owner = cluster.network.instances[A] = Owner()
    owner.version = 2
    here.service.handle_changes(ResourceType.GRANT, handle)
    names = ["alice", "carol", "robot", "nobody"]
    for name in names:
        assert await here.service.intake.accept(A, event(f"g-{name}", 2, recipient=name))

    async def everything_was_read(calls: int) -> None:
        async with asyncio.timeout(5):
            while len(cluster.network.calls) < calls or any(
                row.resource is None for row in await here.rows(FederationInboundSyncRow)
            ):
                await asyncio.sleep(0.01)
        assert len(cluster.network.calls) == calls

    async with running(here.runtime.intake):
        # Alice's change takes as long as it wants, for example because her account is
        # locked. The next resources are read all the same.
        await everything_was_read(4)
        # Nor does it show when the same or an older event is sent again, or when there
        # is room for only one more.
        for calls, version in ((8, 2), (12, 1)):
            # An answer that is as old as the event is good enough for it, for everybody.
            owner.version = version
            for name in names:
                again = event(f"g-{name}", version, recipient=name)
                assert await here.service.intake.accept(A, again)
            await everything_was_read(calls)
        full = IntakeStore(here.factory, max_rows_per_instance=1)
        assert await full.accept(A, event("g-more", 1, recipient="nobody"))
        await everything_was_read(13)
        assert handled == []
        may_end.set()
        async with asyncio.timeout(10):
            while await here.count(FederationInboundSyncRow):
                await asyncio.sleep(0.01)
    # The same request comes for everyone, but only a real person gets something.
    assert Counter(call.subject for call in cluster.network.calls) == {
        f"@{name}@here.example.org": 4 if name == "nobody" else 3 for name in names
    }
    assert set(handled) == {ALICE}
    assert await here.count(FederationInboundSyncRow) == 0


@both_databases
async def test_a_profile_change_has_no_recipient_and_no_metadata(cluster: Cluster) -> None:
    here = await cluster.replica()
    await here.know(A)
    changes: list[RemoteChange] = []

    async def handle(change: RemoteChange) -> None:
        changes.append(change)

    here.service.handle_changes(ResourceType.PROFILE, handle)
    await here.service.intake.accept(A, event("bob", 4, recipient=None))
    await settle(here.runtime.intake)
    [change] = changes
    assert (change.kind, change.resource_id, change.version) == ("profile.updated", "bob", 4)
    assert (change.recipient_email, change.resource) == (None, None)
    assert cluster.network.calls == []


@both_databases
async def test_events_without_a_handler_wait_and_cause_no_request(
    cluster: Cluster, clock: Clock
) -> None:
    here = await cluster.replica()
    await here.know(A)
    await add_person(here.factory, ALICE, "alice")
    cluster.network.instances[A] = Owner()
    await here.service.intake.accept(A, event("g-1", 1))
    await here.service.intake.accept(A, event("bob", 1, recipient=None))
    await settle(here.runtime.intake)
    assert cluster.network.calls == []
    assert await here.count(FederationInboundSyncRow) == 2

    handled = []

    async def handle(change: RemoteChange) -> None:
        handled.append(change.resource_id)

    here.service.handle_changes(ResourceType.GRANT, handle)
    with pytest.raises(ValueError, match="already"):
        here.service.handle_changes(ResourceType.GRANT, handle)
    await settle(here.runtime.intake)
    assert handled == ["g-1"]
    clock.advance(days=14)
    assert await here.service.intake.remove_expired() == 0
    clock.advance(seconds=1)
    assert await here.service.intake.remove_expired() == 1
    assert await here.count(FederationInboundSyncRow) == 0


@both_databases
async def test_a_resource_that_fails_waits_alone(
    cluster: Cluster, clock: Clock, caplog: pytest.LogCaptureFixture
) -> None:
    here = await cluster.replica()
    await here.know(A)
    await add_person(here.factory, ALICE, "alice")
    cluster.network.instances[A] = Owner()
    handled = []

    async def handle(change: RemoteChange) -> None:
        handled.append(change.resource_id)
        if change.resource_id == "bad" and len(handled) < 3:
            raise RuntimeError("secret content")

    here.service.handle_changes(ResourceType.GRANT, handle)
    await here.service.intake.accept(A, event("bad", 1))
    await here.service.intake.accept(A, event("good", 1))
    with caplog.at_level(logging.INFO):
        await settle(here.runtime.intake)
    assert sorted(handled) == ["bad", "good"]
    [logged] = [entry for entry in caplog.records if entry.levelno >= logging.ERROR]
    assert "secret content" not in caplog.text + str(logged.extra_data)
    clock.advance(minutes=1)
    await settle(here.runtime.intake)
    assert handled[2:] == ["bad"]
    # Its owner sees nothing of the failure: what was read is kept.
    assert len(cluster.network.calls) == 2
    assert await here.count(FederationInboundSyncRow) == 0


@both_databases
@pytest.mark.parametrize(
    ("response", "error", "waits"),
    [
        (answer(404), "not_found", "resource"),
        (answer(401), "http_401", "instance"),
        (answer(503), "http_503", "instance"),
        (answer(200, b"not json"), "invalid_metadata", "resource"),
        (answer(200, metadata(status="paused")), "invalid_metadata", "resource"),
        (answer(200, metadata(title="two\nlines")), "invalid_metadata", "resource"),
        # From before the event, which is about version 2.
        (answer(200, metadata(version=1)), "outdated_metadata", "resource"),
        # An instance speaks only for its own people.
        (answer(200, metadata(owner_handle="@bob@c.example.org")), "invalid_metadata", "resource"),
    ],
)
async def test_an_unusable_answer_changes_nothing_and_is_repeated(
    cluster: Cluster, clock: Clock, response: Any, error: str, waits: str
) -> None:
    here = await cluster.replica()
    await here.know(A)
    await add_person(here.factory, ALICE, "alice")
    owner = cluster.network.instances[A] = Owner()
    owner.version, owner.response = 2, response
    handled = []

    async def handle(change: RemoteChange) -> None:
        handled.append(change.resource_id)

    here.service.handle_changes(ResourceType.GRANT, handle)
    for resource_id in ("g-1", "g-2"):
        await here.service.intake.accept(A, event(resource_id, 2))
    await settle(here.runtime.intake)
    assert handled == []
    assert await here.count(FederationInboundSyncRow) == 2
    assert len(cluster.network.calls) == (1 if waits == "instance" else 2)
    [row] = await here.rows(FederationInstanceRow)
    assert row.last_error == error
    assert (row.intake_failures, row.outbox_failures) == (1 if waits == "instance" else 0, 0)

    owner.response = None
    clock.advance(minutes=1)
    await settle(here.runtime.intake)
    assert sorted(handled) == ["g-1", "g-2"]


@both_databases
async def test_a_blocked_instance_is_asked_nothing(cluster: Cluster) -> None:
    here = await cluster.replica()
    await here.know(A)
    await add_person(here.factory, ALICE, "alice")
    cluster.network.instances[A] = Owner()
    handled = []

    async def handle(change: RemoteChange) -> None:
        handled.append(change.resource_id)

    here.service.handle_changes(ResourceType.GRANT, handle)
    await here.service.intake.accept(A, event("g-1", 1))
    for key, value in (("blocked_instances", [A]), ("mode", "off")):
        await here.set(key, value)
        await settle(here.runtime.intake)
        assert cluster.network.calls == []
    await here.set("blocked_instances", [])
    await here.set("mode", "open")
    await settle(here.runtime.intake)
    assert handled == ["g-1"]


# --- Two controllers on one PostgreSQL database ---


def work_of(replica: Replica, name: str) -> Any:
    """What the application runs with the lease of this name."""
    runtime = replica.runtime
    return {"outbox": runtime.outbox_worker, "intake": runtime.intake}[name]


@asynccontextmanager
async def leased(replica: Replica, name: str = "outbox") -> AsyncIterator[asyncio.Task[None]]:
    """Run a worker the way the application does, with the cluster's lease and signals."""
    worker = work_of(replica, name)
    signals = ClusterSignalService(
        database_url=postgres_dsn(replica),
        controller_id=replica.name,
        session_factory=replica.factory,
        event_bus=EventBus(),
        scope_provider=lambda: [],
        reconcile_interval_seconds=3600,
        federation_waker=replica.service.wakeup.wake,
    )
    task = asyncio.create_task(
        run_periodic_maintenance(
            worker.run,
            stop=asyncio.Event(),
            interval_seconds=0.05,
            resource_key=f"federation-{name}",
            lease_store=DatabaseLeaseStore(replica.factory),
        )
    )
    await signals.start()
    try:
        yield task
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        await signals.stop()


def postgres_dsn(replica: Replica) -> str:
    return replica.engine.url.render_as_string(hide_password=False)


async def lease_holder(replica: Replica) -> str | None:
    async with replica.factory() as session:
        return await session.scalar(select(CoordinationLeaseRow.owner_id))


async def test_one_controller_delivers_and_the_other_wakes_it(cluster: Cluster) -> None:
    # Nobody looks again on their own during this test.
    options = {"interval_seconds": 3600}
    first, second = await cluster.replica(**options), await cluster.replica(**options)
    ids = await first.know(A)
    async with leased(first):
        async with asyncio.timeout(10):
            while await lease_holder(first) is None:
                await asyncio.sleep(0.01)
        async with leased(second):
            await asyncio.sleep(1)  # Both listen, and the first look is over.
            for version, replica in enumerate((first, second, second, first), start=1):
                await enqueue(replica, changed(ids[A], "g-1", version))
                await eventually(
                    lambda version=version: ("g-1", version) in cluster.network.events(), seconds=5
                )
    assert cluster.network.events() == [("g-1", version) for version in range(1, 5)]
    assert {call.replica for call in cluster.network.calls} == {first.name}


class Killed(BaseException):
    """The process is gone: nothing that follows in it happens."""


@asynccontextmanager
async def dying(replica: Replica, name: str) -> AsyncIterator[asyncio.Task[None]]:
    """Run a leased worker that gets no chance to clean up when it stops."""
    worker = work_of(replica, name)

    class DeadLeases(DatabaseLeaseStore):
        async def release(self, lease: Any) -> Any:
            raise Killed

    task = asyncio.create_task(
        run_periodic_maintenance(
            worker.run,
            stop=asyncio.Event(),
            interval_seconds=0.05,
            resource_key=f"federation-{name}",
            lease_store=DeadLeases(replica.factory),
        )
    )
    try:
        yield task
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Killed):
            await task


async def expire_lease(replica: Replica) -> None:
    """Let the time pass that a dead controller's lease lasts."""
    async with replica.factory() as session:
        await session.execute(
            update(CoordinationLeaseRow).values(
                lease_expires_at=CoordinationLeaseRow.lease_expires_at - timedelta(minutes=5)
            )
        )
        await session.commit()


@pytest.mark.parametrize("moment", ["before the answer", "after the answer"])
async def test_a_delivery_that_dies_with_its_controller_is_repeated(
    cluster: Cluster, moment: str
) -> None:
    first, second = await cluster.replica(), await cluster.replica()
    ids = await first.know(A)
    arrived = asyncio.Event()

    async def dies_with_the_sender(call: Call) -> Any:
        if call.replica == first.name:
            arrived.set()
            if moment == "before the answer":
                await asyncio.Event().wait()
        return await accepts(call)

    if moment == "after the answer":
        # The other side has the event, but nothing is written here any more.
        async def never_settles(*_: Any) -> None:
            await asyncio.Event().wait()

        first.runtime.outbox_worker._step.__self__._settle = never_settles

    cluster.network.instances[A] = dies_with_the_sender
    await enqueue(first, changed(ids[A], "g-1", 1), changed(ids[A], "g-2", 1))
    async with dying(first, "outbox"):
        await asyncio.wait_for(arrived.wait(), 10)
        await enqueue(second, changed(ids[A], "g-1", 2))
        async with leased(second):
            # The dead controller's lease keeps the other one out until it ends.
            await asyncio.sleep(0.5)
            assert {call.replica for call in cluster.network.calls} == {first.name}
    await expire_lease(second)
    async with leased(second), asyncio.timeout(10):
        while await second.count(FederationOutboxRow):
            await asyncio.sleep(0.01)
    by_second = [call for call in cluster.network.calls if call.replica == second.name]
    # Everything is sent, and nothing old after something newer.
    sent = sorted((call.body["resource_id"], call.body["version"]) for call in by_second)
    assert sent == [("g-1", 2), ("g-2", 1)]


async def test_intake_that_dies_with_its_controller_is_repeated(cluster: Cluster) -> None:
    first, second = await cluster.replica(), await cluster.replica()
    await first.know(A)
    await add_person(first.factory, ALICE, "alice")
    cluster.network.instances[A] = Owner()
    applied: list[tuple[str, int]] = []
    working = asyncio.Event()

    async def dies(change: RemoteChange) -> None:
        applied.append((first.name, change.version))
        working.set()
        await asyncio.Event().wait()

    async def works(change: RemoteChange) -> None:
        applied.append((second.name, change.version))

    first.service.handle_changes(ResourceType.GRANT, dies)
    second.service.handle_changes(ResourceType.GRANT, works)
    await first.service.intake.accept(A, event("g-1", 1))
    async with dying(first, "intake"):
        await asyncio.wait_for(working.wait(), 10)
    await expire_lease(second)
    async with leased(second, "intake"):
        async with asyncio.timeout(10):
            while await second.count(FederationInboundSyncRow):
                await asyncio.sleep(0.01)
    assert applied == [(first.name, 1), (second.name, 1)]


async def test_controllers_that_replace_events_at_once_do_not_deadlock(cluster: Cluster) -> None:
    replicas = [await cluster.replica() for _ in range(2)]
    ids = await replicas[0].know(A, B)
    events = [
        (origin, f"g-{number}", version)
        for version in range(1, 11)
        for origin in (A, B)
        for number in range(4)
    ]

    async def replace(replica: Replica, version: int, *, backwards: bool) -> None:
        batch = [changed(ids[origin], name, version) for origin, name, v in events if v == version]
        await enqueue(replica, *(reversed(batch) if backwards else batch))

    async with running(replicas[0].runtime.outbox_worker):
        await asyncio.gather(
            *(
                replace(replicas[version % 2], version, backwards=bool(version % 3))
                for version in range(1, 11)
            )
        )
        async with asyncio.timeout(20):
            while await replicas[1].count(FederationOutboxRow):
                await asyncio.sleep(0.05)
    for origin in (A, B):
        assert {(f"g-{number}", 10) for number in range(4)} <= set(cluster.network.events(origin))


async def test_changes_from_two_controllers_are_sent_in_order(cluster: Cluster) -> None:
    replicas = [await cluster.replica() for _ in range(2)]
    ids = await replicas[0].know(A)
    async with replicas[0].engine.begin() as connection:
        await connection.execute(text("CREATE TABLE documents (version INTEGER)"))
        await connection.execute(text("INSERT INTO documents VALUES (0)"))

    async def change(replica: Replica) -> None:
        for _ in range(20):
            async with replica.factory() as session:
                version = await session.scalar(
                    text("UPDATE documents SET version = version + 1 RETURNING version")
                )
                await enqueue_events(session, [changed(ids[A], "g-1", version)])
                await session.commit()

    async with running(replicas[0].runtime.outbox_worker):
        await asyncio.gather(*(change(replica) for replica in replicas))
        await eventually(lambda: ("g-1", 40) in cluster.network.events())
    versions = [version for _, version in cluster.network.events()]
    assert versions == sorted(set(versions))


async def test_a_setting_changed_on_one_controller_applies_on_all(cluster: Cluster) -> None:
    first, second = await cluster.replica(), await cluster.replica()

    async def seen() -> tuple[bool, bool]:
        return (
            await first.service.policy.is_active_toward(A),
            await second.service.policy.is_active_toward(A),
        )

    assert await seen() == (True, True)
    await first.set("blocked_instances", [A])
    assert await seen() == (False, False)
    await second.set("blocked_instances", [])
    await second.set("mode", "off")
    assert await seen() == (False, False)
    await first.set("mode", "allowlist")
    assert await seen() == (False, False)
    await first.set("trusted_instances", [A])
    assert await seen() == (True, True)
