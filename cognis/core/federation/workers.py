"""One job at a time per instance, many instances at once (spec section 6.5).

Delivery and intake both work through durable rows that belong to instances. Rows
survive any crash, so a job may run twice, and what it does must allow that.

Lock order: a transaction that writes both an instance row and rows that belong to it
writes the instance row first, as callers of ``ensure_instance`` do.
"""

from __future__ import annotations

import asyncio
import traceback
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from time import monotonic
from typing import Any, Protocol, cast

from sqlalchemy import TIMESTAMP, ColumnElement, case, event, literal, or_, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import InstrumentedAttribute, Session

from cognis.core.cluster_signals import (
    CHANNEL,
    ClusterSignal,
    ClusterSignalKind,
    ClusterSignalScope,
)
from cognis.core.federation.identity import InstanceOrigin
from cognis.core.federation.instances import utc_now
from cognis.logging import get_logger
from cognis.store.federation_models import FederationInstanceRow

logger = get_logger(__name__)

_PACKAGE_DIR = str(Path(__file__).parents[2])
_FIRST_WAIT = timedelta(minutes=1)
_LONGEST_WAIT = timedelta(hours=6)
_PAUSE = timedelta(hours=1)

WAKEUP_KEY = "federation_wakeup"
_WAKEUP_PENDING = "federation_wakeup_pending"


@dataclass(frozen=True, slots=True)
class Instance:
    """An instance with waiting rows."""

    instance_id: str
    origin: InstanceOrigin


def backoff(failures: int) -> timedelta:
    """Return the wait after this many failures in a row: 1 minute doubling to 6 hours."""
    # 9 doublings pass the limit; without a bound the number would grow for ever.
    return min(_FIRST_WAIT * (1 << min(failures - 1, 9)), _LONGEST_WAIT)


@dataclass(frozen=True, slots=True)
class Backoff:
    """One worker's backoff toward each instance, in columns of the instance row."""

    failures: InstrumentedAttribute[int]
    retry_at: InstrumentedAttribute[datetime | None]
    failing_since: InstrumentedAttribute[datetime | None]

    def is_over(self, now: datetime) -> ColumnElement[bool]:
        """Match instances that may be called now."""
        return or_(self.retry_at.is_(None), self.retry_at <= now)

    async def clear(self, session: AsyncSession, instance_id: str, *, contact_at: datetime) -> None:
        """Forget the failures, because the instance answered properly."""
        await session.execute(
            update(FederationInstanceRow)
            .where(FederationInstanceRow.instance_id == instance_id)
            .values(
                {
                    self.failures: 0,
                    self.retry_at: None,
                    self.failing_since: None,
                    FederationInstanceRow.last_contact_at: contact_at,
                }
            )
        )

    async def extend(
        self, session: AsyncSession, instance_id: str, error: str, now: datetime
    ) -> None:
        """Wait longer than last time. ``error`` is a code from this package, never content."""
        # A due instance that was not tried for long: federation was off, the instance
        # blocked, or no controller running.
        paused = self.retry_at < now - _PAUSE
        since = case(
            (or_(self.failing_since.is_(None), paused), literal(now, TIMESTAMP(timezone=True))),
            else_=self.failing_since,
        )
        failures = await session.scalar(
            update(FederationInstanceRow)
            .where(FederationInstanceRow.instance_id == instance_id)
            .values({self.failures: self.failures + 1, self.failing_since: since})
            .returning(self.failures)
        )
        await session.execute(
            update(FederationInstanceRow)
            .where(FederationInstanceRow.instance_id == instance_id)
            .values(
                {
                    self.retry_at: now + backoff(cast(int, failures)),
                    FederationInstanceRow.last_error: error,
                    FederationInstanceRow.last_error_at: now,
                }
            )
        )


OUTBOX_BACKOFF = Backoff(
    FederationInstanceRow.outbox_failures,
    FederationInstanceRow.outbox_retry_at,
    FederationInstanceRow.outbox_failing_since,
)
INTAKE_BACKOFF = Backoff(
    FederationInstanceRow.intake_failures,
    FederationInstanceRow.intake_retry_at,
    FederationInstanceRow.intake_failing_since,
)


def describe_error(exc: Exception) -> dict[str, str]:
    """Name an error and its innermost place in Cognis. Its message could quote content."""
    places = [
        f"{Path(frame.filename).name}:{frame.lineno}"
        for frame in traceback.extract_tb(exc.__traceback__)
        if frame.filename.startswith(_PACKAGE_DIR)
    ]
    return {"error": type(exc).__name__, "at": places[-1] if places else "unknown"}


class InstanceWorker:
    """Keeps one job running for every instance that has something due.

    ``run`` never returns. ``run_periodic_maintenance`` gives it a lease, so one replica
    runs it, and cancels it when the lease is lost.
    """

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        backoff: Backoff,
        due: Callable[[], Awaitable[Sequence[Instance]]],
        step: Callable[[Instance], Awaitable[bool]],
        concurrency: int = 16,
        turn_seconds: float = 20.0,
        interval_seconds: float = 30.0,
    ) -> None:
        """``due`` lists the instances that ``step`` could do something for.

        ``step`` handles one row, and returns False when the instance has no more or is
        in backoff. An instance that needs longer than ``turn_seconds`` goes behind the
        waiting ones, so slow instances cannot keep every place. ``interval_seconds``
        bounds how late a lost wake-up or an ended backoff is noticed.
        """
        self._session_factory = session_factory
        self._backoff = backoff
        self._due = due
        self._step = step
        self._concurrency = concurrency
        self._turn = turn_seconds
        self._interval = interval_seconds
        self._changed = asyncio.Event()

    def wake(self) -> None:
        """Look for due instances now."""
        self._changed.set()

    async def run(self) -> None:
        """Start jobs until cancelled, or until the database fails."""
        jobs: dict[str, asyncio.Task[None]] = {}
        # When each instance with work had its last turn.
        turns: dict[str, float] = {}
        try:
            while True:
                # Cleared before the look, so a change during it causes another one.
                self._changed.clear()
                for instance_id, job in list(jobs.items()):
                    if job.done():
                        del jobs[instance_id]
                        job.result()
                if len(jobs) < self._concurrency:
                    due = {instance.instance_id: instance for instance in await self._due()}
                    turns = {key: turns[key] for key in turns if key in due or key in jobs}
                    waiting = sorted(due.keys() - jobs.keys(), key=lambda key: turns.get(key, 0.0))
                    for instance_id in waiting[: self._concurrency - len(jobs)]:
                        turns[instance_id] = monotonic()
                        jobs[instance_id] = self._start(due[instance_id])
                try:
                    async with asyncio.timeout(self._interval):
                        await self._changed.wait()
                except TimeoutError:
                    pass
        finally:
            for job in jobs.values():
                job.cancel()
            await asyncio.gather(*jobs.values(), return_exceptions=True)

    def _start(self, instance: Instance) -> asyncio.Task[None]:
        job = asyncio.create_task(
            self._take_turn(instance), name=f"federation-job:{instance.instance_id}"
        )
        # Rows can arrive after the job's last look and before its end, and other
        # instances may be waiting for its place.
        job.add_done_callback(lambda _: self._changed.set())
        return job

    async def _take_turn(self, instance: Instance) -> None:
        ends = monotonic() + self._turn
        try:
            while await self._step(instance) and monotonic() < ends:
                pass
        except Exception as exc:
            # A defect that one instance triggers must not stop work for the others.
            logger.error(
                "Federation work for an instance failed unexpectedly",
                extra={"extra_data": {"instance": instance.origin, **describe_error(exc)}},
            )
            async with self._session_factory() as session:
                await self._backoff.extend(
                    session, instance.instance_id, "internal_error", utc_now()
                )
                await session.commit()


class Wakeable(Protocol):
    """Something that looks for work, or for a result, when rows changed."""

    def wake(self) -> None:
        """Look now."""


class FederationWakeup:
    """Wakes the workers of every replica once a transaction with new rows commits.

    Put it into the session factory's ``info`` as :data:`WAKEUP_KEY`. Without it, and
    after a lost signal, the workers find the rows with their next periodic look.
    """

    def __init__(self, controller_id: str) -> None:
        """``controller_id`` is the one that this replica's cluster signals carry."""
        self._controller_id = controller_id
        self._workers: list[Wakeable] = []

    def add(self, worker: Wakeable) -> None:
        """Wake this worker from now on."""
        self._workers.append(worker)

    def wake(self) -> None:
        """Wake the workers of this process."""
        for worker in self._workers:
            worker.wake()

    async def after_commit(self, session: AsyncSession) -> None:
        """Wake here and, over PostgreSQL, on the other replicas."""
        session.info[_WAKEUP_PENDING] = True
        if session.get_bind().dialect.name != "postgresql":
            return
        signal = ClusterSignal(
            kind=ClusterSignalKind.FEDERATION_CHANGED,
            origin_controller_id=self._controller_id,
            scope=ClusterSignalScope(),
            revision=uuid.uuid4().hex,
        )
        await session.execute(
            text("SELECT pg_notify(:channel, :payload)"),
            {"channel": CHANNEL, "payload": signal.encoded()},
        )


async def wake_after_commit(session: AsyncSession) -> None:
    """Wake the federation workers when the session's transaction commits."""
    wakeup: Any = session.info.get(WAKEUP_KEY)
    if wakeup is not None:
        await wakeup.after_commit(session)


@event.listens_for(Session, "after_commit")
def _committed(session: Session) -> None:
    # The release of a savepoint is reported as a commit too.
    if session.info.get(_WAKEUP_PENDING) and not session.in_nested_transaction():
        session.info[_WAKEUP_PENDING] = False
        session.info[WAKEUP_KEY].wake()
