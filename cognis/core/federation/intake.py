"""Events from other instances: stored at once, looked into by one worker (spec 6.5, 8.4).

A row says that a resource of another instance has to be read again. It goes away only
when the version it names was dealt with, so an event that arrives meanwhile is not lost,
and work that a crash interrupts is repeated.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from prometheus_client import Counter
from sqlalchemy import ColumnElement, and_, delete, exists, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.federation.events import (
    EventKind,
    FederationEvent,
    ResourceMetadata,
    ResourceType,
)
from cognis.core.federation.identity import (
    FederatedHandle,
    InstanceOrigin,
    origin_authority,
)
from cognis.core.federation.instances import affected_rows, dialect_insert, utc_now
from cognis.core.federation.policy import FederationPolicy
from cognis.core.federation.remote import MetadataUnavailableError, read_metadata
from cognis.core.federation.transport import FederationHttpClient, FederationUnreachableError
from cognis.core.federation.workers import (
    INTAKE_BACKOFF,
    Instance,
    InstanceWorker,
    backoff,
    describe_error,
    wake_after_commit,
)
from cognis.logging import get_logger
from cognis.store.federation_models import FederationInboundSyncRow, FederationInstanceRow
from cognis.store.models import User

logger = get_logger(__name__)

MAX_ROWS_PER_INSTANCE = 1_000
ROW_LIFETIME = timedelta(days=14)

INBOUND_EVENTS = Counter(
    "cognis_federation_inbound_events_total",
    "Events from other instances by what became of them",
    ["outcome"],
)


@dataclass(frozen=True, slots=True)
class RemoteChange:
    """Something changed on another instance. Everything in it is untrusted content."""

    instance_id: str
    origin: InstanceOrigin
    kind: EventKind
    resource_type: ResourceType
    resource_id: str
    # The newest version an event named. The one in ``resource`` is never older.
    version: int
    # Identifies the stored event that this work is for.
    generation: str
    # The local person it concerns. None only for ``profile.updated``.
    recipient_email: str | None
    # What the owner answered just now. None only for ``profile.updated``, whose handler
    # reads the profile itself.
    resource: ResourceMetadata | None


# Applies one change, after checking what only the feature knows, such as the person's
# block list. It can be called again with the same or an older state and must then change
# nothing: store the version with the state, apply only newer versions, never leave a
# terminal status, create nothing for an unknown resource that is already terminal, and
# create something only if ``is_latest`` says so. Any error repeats the call later.
#
# It runs only for people who exist here, and the sender must not notice that. So it
# sends nothing to the sender's instance. The exception is ``profile.updated``, which
# concerns no person here: its handler reads the profile, and
# ``FederationUnreachableError`` then makes the whole instance wait.
RemoteChangeHandler = Callable[[RemoteChange], Awaitable[None]]


class _RowFailedError(Exception):
    """This resource cannot be handled now, while others of the instance can."""

    def __init__(self, error: str) -> None:
        super().__init__(error)
        self.error = error


class _InstanceFailedError(Exception):
    """The instance does not answer properly."""

    def __init__(self, error: str) -> None:
        super().__init__(error)
        self.error = error


class IntakeStore:
    """Where the events endpoint puts what it accepted."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        max_rows_per_instance: int = MAX_ROWS_PER_INSTANCE,
    ) -> None:
        """``max_rows_per_instance`` bounds what one instance can make this one keep."""
        self._session_factory = session_factory
        self._max_rows = max_rows_per_instance

    async def accept(self, origin: InstanceOrigin, event: FederationEvent) -> bool:
        """Store an event of a verified instance. False means that it has to wait.

        The recipient is stored as it is. Neither the answer nor its timing may depend on
        whether that person exists, and neither may whether the resource is read again. So
        a row that was read counts as gone, as it soon is for people who do not exist: it
        takes no room, and any event about it, also an older one, starts from the beginning.
        """
        now = utc_now()
        async with self._session_factory() as session:
            # Also locks the instance, so the count below is exact.
            instance_id = await session.scalar(
                update(FederationInstanceRow)
                .where(FederationInstanceRow.origin == origin)
                .values(last_contact_at=now)
                .returning(FederationInstanceRow.instance_id)
            )
            accepted = instance_id is not None and await self._has_room(session, instance_id, event)
            if accepted:
                content = {
                    "kind": event.kind.value,
                    "recipient": event.recipient,
                    "version": event.version,
                    "generation": uuid.uuid4().hex,
                    "resource": None,
                    "received_at": now,
                    "failures": 0,
                    "retry_at": None,
                }
                await session.execute(
                    dialect_insert(session, FederationInboundSyncRow)
                    .values(
                        instance_id=instance_id,
                        resource_type=event.resource_type.value,
                        resource_id=event.resource_id,
                        **content,
                    )
                    .on_conflict_do_update(
                        index_elements=["instance_id", "resource_type", "resource_id"],
                        set_=content,
                        where=or_(
                            FederationInboundSyncRow.version < event.version,
                            FederationInboundSyncRow.resource.is_not(None),
                        ),
                    )
                )
                await wake_after_commit(session)
            await session.commit()
        INBOUND_EVENTS.labels(outcome="accepted" if accepted else "over_limit").inc()
        return accepted

    async def _has_room(
        self, session: AsyncSession, instance_id: str, event: FederationEvent
    ) -> bool:
        rows = select(func.count()).where(
            FederationInboundSyncRow.instance_id == instance_id,
            FederationInboundSyncRow.resource.is_(None),
        )
        if (await session.scalar(rows) or 0) < self._max_rows:
            return True
        # A newer version of a resource that already waits takes no room.
        return bool(
            await session.scalar(
                rows.where(
                    FederationInboundSyncRow.resource_type == event.resource_type.value,
                    FederationInboundSyncRow.resource_id == event.resource_id,
                )
            )
        )

    async def remove_expired(self) -> int:
        """Delete rows that nobody could deal with for 14 days.

        Unlike our own events they do not outlast a pause of federation: other instances
        write them, so nothing may keep them for ever.
        """
        async with self._session_factory() as session:
            result = await session.execute(
                delete(FederationInboundSyncRow)
                .where(FederationInboundSyncRow.received_at < utc_now() - ROW_LIFETIME)
                .execution_options(synchronize_session=False)
            )
            await session.commit()
        if expired := affected_rows(result):
            INBOUND_EVENTS.labels(outcome="expired").inc(expired)
            logger.warning(
                "Gave up on events from other instances",
                extra={"extra_data": {"events": expired}},
            )
        return expired


async def is_latest(session: AsyncSession, change: RemoteChange) -> bool:
    """Tell a handler, in the transaction that creates something, if nothing overtook it.

    Another controller may have handled a newer state meanwhile, for example an end for
    which it had nothing to change here. The stored event waits until its work is done, and
    any later event replaces it. If it does not wait any more, somebody else did this work
    already, or newer work was done or is waiting.
    """
    waiting = FederationInboundSyncRow
    return bool(
        await session.scalar(
            select(
                exists().where(
                    waiting.instance_id == change.instance_id,
                    waiting.resource_type == change.resource_type.value,
                    waiting.resource_id == change.resource_id,
                    waiting.generation == change.generation,
                )
            )
        )
    )


class IntakeProcessor:
    """Reads changed resources from their owners and hands them to the handlers.

    These are two jobs. An owner sees when its resources are read, so the reading job does
    the same for every recipient and never looks for the person (section 8.4). It stores the
    answer. The applying job works with stored answers only, so neither an error nor a lock
    that it waits for changes anything that the owner can see.

    Rows of a type without a handler wait: a later version of Cognis may know the type.
    """

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        client: FederationHttpClient,
        policy: FederationPolicy,
        *,
        origin: InstanceOrigin,
        handlers: Mapping[ResourceType, RemoteChangeHandler],
        **worker_options: Any,
    ) -> None:
        """``worker_options`` go to both :class:`InstanceWorker` objects."""
        self._session_factory = session_factory
        self._client = client
        self._policy = policy
        self._authority = origin_authority(origin)
        self._handlers = handlers
        self.workers = tuple(
            InstanceWorker(
                session_factory=session_factory,
                backoff=INTAKE_BACKOFF,
                due=due,
                step=step,
                **worker_options,
            )
            for due, step in (
                (self._due_to_read, self._read_next),
                (self._due_to_apply, self._apply_next),
            )
        )

    async def run(self) -> None:
        """Do both jobs until cancelled, or until the database fails."""
        async with asyncio.TaskGroup() as jobs:
            for worker in self.workers:
                jobs.create_task(worker.run())

    def _is_due(self, *, read: bool) -> ColumnElement[bool]:
        resource = FederationInboundSyncRow.resource
        return and_(
            FederationInboundSyncRow.resource_type.in_([kind.value for kind in self._handlers]),
            resource.is_not(None) if read else resource.is_(None),
            or_(
                FederationInboundSyncRow.retry_at.is_(None),
                FederationInboundSyncRow.retry_at <= utc_now(),
            ),
        )

    async def _due_to_read(self) -> Sequence[Instance]:
        return await self._due(self._is_due(read=False), INTAKE_BACKOFF.is_over(utc_now()))

    async def _due_to_apply(self) -> Sequence[Instance]:
        return await self._due(self._is_due(read=True))

    async def _due(self, *which: ColumnElement[bool]) -> Sequence[Instance]:
        state = await self._policy.read()
        if not state.active:
            return []
        async with self._session_factory() as session:
            rows = await session.execute(
                select(FederationInstanceRow.instance_id, FederationInstanceRow.origin)
                .join(FederationInboundSyncRow)
                .where(*which)
                .distinct()
            )
        due = [Instance(row.instance_id, InstanceOrigin(row.origin)) for row in rows]
        return [instance for instance in due if state.active_toward(instance.origin)]

    async def _next(self, instance: Instance, *, read: bool) -> FederationInboundSyncRow | None:
        if not await self._policy.is_active_toward(instance.origin):
            return None
        async with self._session_factory() as session:
            row: FederationInboundSyncRow | None = await session.scalar(
                select(FederationInboundSyncRow)
                .where(
                    FederationInboundSyncRow.instance_id == instance.instance_id,
                    self._is_due(read=read),
                )
                .order_by(FederationInboundSyncRow.received_at)
                .limit(1)
            )
        return row

    # --- What the owner can see ---

    async def _read_next(self, instance: Instance) -> bool:
        row = await self._next(instance, read=False)
        if row is None:
            return False
        try:
            if row.recipient is None:
                await self._call_handler(instance, row, None, None)
                await self._settle(instance, row)
                INBOUND_EVENTS.labels(outcome="applied").inc()
            else:
                await self._keep(instance, row, await self._read_resource(instance, row))
        except _InstanceFailedError as exc:
            await self._instance_failed(instance, exc.error)
            return False
        except _RowFailedError as exc:
            await self._row_failed(instance, row, exc.error)
        return True

    async def _keep(
        self, instance: Instance, row: FederationInboundSyncRow, resource: ResourceMetadata
    ) -> None:
        async with self._session_factory() as session:
            await INTAKE_BACKOFF.clear(session, instance.instance_id, contact_at=utc_now())
            kept = await session.scalar(
                select(func.count()).where(
                    FederationInboundSyncRow.instance_id == instance.instance_id,
                    FederationInboundSyncRow.resource.is_not(None),
                )
            )
            if (kept or 0) < MAX_ROWS_PER_INSTANCE:
                await session.execute(
                    update(FederationInboundSyncRow)
                    .where(_is_unchanged(row))
                    .values(resource=resource.model_dump(mode="json"), failures=0, retry_at=None)
                )
            else:
                # Something is wrong here, and the sender must not notice that either.
                await session.execute(delete(FederationInboundSyncRow).where(_is_unchanged(row)))
                INBOUND_EVENTS.labels(outcome="dropped").inc()
            await wake_after_commit(session)
            await session.commit()

    async def _read_resource(
        self, instance: Instance, row: FederationInboundSyncRow
    ) -> ResourceMetadata:
        assert row.recipient is not None
        try:
            resource = await read_metadata(
                self._client,
                instance.origin,
                ResourceType(row.resource_type),
                row.resource_id,
                reader=FederatedHandle(row.recipient, self._authority),
            )
        except MetadataUnavailableError as exc:
            raise (
                _InstanceFailedError(exc.error) if exc.instance_wide else _RowFailedError(exc.error)
            ) from None
        # An answer from before the event, for example from a cache, would lose the change.
        if resource.version < row.version:
            raise _RowFailedError("outdated_metadata")
        return resource

    # --- What stays here ---

    async def _apply_next(self, instance: Instance) -> bool:
        row = await self._next(instance, read=True)
        if row is None:
            return False
        assert row.recipient is not None
        email = await self._active_person(row.recipient)
        try:
            if email is not None:
                resource = ResourceMetadata.model_validate(row.resource)
                await self._call_handler(instance, row, email, resource)
        except (_InstanceFailedError, _RowFailedError) as exc:
            await self._row_failed(instance, row, exc.error)
            return True
        async with self._session_factory() as session:
            await session.execute(delete(FederationInboundSyncRow).where(_is_unchanged(row)))
            await session.commit()
        INBOUND_EVENTS.labels(outcome="no_recipient" if email is None else "applied").inc()
        return True

    async def _call_handler(
        self,
        instance: Instance,
        row: FederationInboundSyncRow,
        email: str | None,
        resource: ResourceMetadata | None,
    ) -> None:
        resource_type = ResourceType(row.resource_type)
        change = RemoteChange(
            instance_id=instance.instance_id,
            origin=instance.origin,
            kind=EventKind(row.kind),
            resource_type=resource_type,
            resource_id=row.resource_id,
            version=row.version,
            generation=row.generation,
            recipient_email=email,
            resource=resource,
        )
        try:
            await self._handlers[resource_type](change)
        except FederationUnreachableError:
            raise _InstanceFailedError("unreachable") from None
        except Exception as exc:
            logger.error(
                "Could not apply a change from another instance",
                extra={
                    "extra_data": {
                        "instance": instance.origin,
                        "resource_type": row.resource_type,
                        **describe_error(exc),
                    }
                },
            )
            raise _RowFailedError("handler_failed") from None

    async def _active_person(self, username: str) -> str | None:
        async with self._session_factory() as session:
            email: str | None = await session.scalar(
                select(User.email).where(
                    User.username == username, User.is_active.is_(True), User.role != "system"
                )
            )
        return email

    async def _settle(self, instance: Instance, row: FederationInboundSyncRow) -> None:
        async with self._session_factory() as session:
            await INTAKE_BACKOFF.clear(session, instance.instance_id, contact_at=utc_now())
            await session.execute(delete(FederationInboundSyncRow).where(_is_unchanged(row)))
            await session.commit()

    async def _row_failed(
        self, instance: Instance, row: FederationInboundSyncRow, error: str
    ) -> None:
        async with self._session_factory() as session:
            await session.execute(
                update(FederationInstanceRow)
                .where(FederationInstanceRow.instance_id == instance.instance_id)
                .values(last_error=error, last_error_at=utc_now())
            )
            await session.execute(
                update(FederationInboundSyncRow)
                .where(_is_unchanged(row))
                .values(
                    failures=row.failures + 1,
                    retry_at=utc_now() + backoff(row.failures + 1),
                )
            )
            await session.commit()
        INBOUND_EVENTS.labels(outcome="failed").inc()

    async def _instance_failed(self, instance: Instance, error: str) -> None:
        async with self._session_factory() as session:
            await INTAKE_BACKOFF.extend(session, instance.instance_id, error, utc_now())
            await session.commit()
        INBOUND_EVENTS.labels(outcome="failed").inc()


def _is_unchanged(row: FederationInboundSyncRow) -> ColumnElement[bool]:
    """Match the row only while no other event replaced the one that was handled."""
    return and_(
        FederationInboundSyncRow.instance_id == row.instance_id,
        FederationInboundSyncRow.resource_type == row.resource_type,
        FederationInboundSyncRow.resource_id == row.resource_id,
        FederationInboundSyncRow.generation == row.generation,
    )
