"""Events to other instances: written with the change, delivered by one worker (spec 6.5).

A row is the newest undelivered event of one resource. It goes away only when the exact
event it holds was delivered, so an event that replaces it during a delivery is sent too,
and a delivery that a crash interrupts is repeated. Receivers ignore repetitions.

The same table carries what a local person answered to something from elsewhere, such as
declining a share (spec 8.3). That is one signed request in their name, not an event, but
it has the same life: sent at once, repeated until it arrives, given up after two weeks.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from prometheus_client import Counter
from sqlalchemy import ColumnElement, and_, delete, exists, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.federation.channel_api import CHANNELS_PATH
from cognis.core.federation.events import (
    EVENTS_PATH,
    GRANTS_PATH,
    INVALID_EVENT_CODE,
    EventKind,
    FederationEvent,
    ResourceType,
)
from cognis.core.federation.identity import FederatedHandle, InstanceOrigin, origin_authority
from cognis.core.federation.instances import dialect_insert, utc_now
from cognis.core.federation.policy import FederationPolicy
from cognis.core.federation.tokens import INSTANCE_SUBJECT
from cognis.core.federation.transport import FederationHttpClient, FederationUnreachableError
from cognis.core.federation.wire import load_json_object
from cognis.core.federation.workers import (
    OUTBOX_BACKOFF,
    Instance,
    InstanceWorker,
    wake_after_commit,
)
from cognis.logging import get_logger
from cognis.store.federation_models import FederationInstanceRow, FederationOutboxRow

logger = get_logger(__name__)

EVENT_LIFETIME = timedelta(days=14)
# With the backoff this is most of a day.
_ENOUGH_ATTEMPTS = 10
_MAX_ANSWER_BYTES = 4 * 1024

# Where the owner of each type is told that a person declined, below which no body is sent.
# The owner must answer 200, also when it knew already or ended the resource itself.
DECLINE_PATHS: dict[ResourceType, str] = {
    ResourceType.GRANT: GRANTS_PATH + "/{id}/decline",
    ResourceType.CHANNEL: CHANNELS_PATH + "/{id}/end",
}
_DECLINED = "declined"

OUTBOX_EVENTS = Counter(
    "cognis_federation_outbox_events_total",
    "Events to other instances by delivery outcome",
    ["outcome"],
)


@dataclass(frozen=True, slots=True)
class OutboundEvent:
    """Tell one instance that one of our resources, or a person's profile, changed."""

    # From ``ensure_instance`` or a record that refers to the instance.
    instance_id: str
    kind: EventKind
    resource_type: ResourceType
    resource_id: str
    # Username on the receiving instance; None only for ``profile.updated``.
    recipient: str | None
    # The resource's version after the change.
    version: int


async def enqueue_events(session: AsyncSession, events: Iterable[OutboundEvent]) -> None:
    """Write events in the caller's transaction, together with the change they announce.

    Never commits. Raise the resource's version in the same transaction, under its row
    lock, so that versions commit in order. Each event replaces an older undelivered one
    of the same resource; one older than that changes nothing. Pass all events of a
    transaction in one call: rows are locked in one order, so concurrent callers cannot
    deadlock. Events are also kept while federation is off or the instance is blocked.
    """
    rows: dict[tuple[str, str, str], FederationEvent] = {}
    for item in events:
        event = FederationEvent(
            event_id=uuid.uuid4().hex,
            kind=item.kind,
            resource_type=item.resource_type,
            resource_id=item.resource_id,
            recipient=item.recipient,
            version=item.version,
        )
        key = (item.instance_id, event.resource_type.value, event.resource_id)
        if key not in rows or rows[key].version <= event.version:
            rows[key] = event
    if not rows:
        return
    now = utc_now()
    for (instance_id, resource_type, resource_id), event in sorted(
        rows.items(), key=lambda row: row[0]
    ):
        content = {
            "kind": event.kind.value,
            "recipient": event.recipient,
            "version": event.version,
            "event_id": event.event_id,
            "enqueued_at": now,
            "attempts": 0,
        }
        await session.execute(
            dialect_insert(session, FederationOutboxRow)
            .values(
                instance_id=instance_id,
                resource_type=resource_type,
                resource_id=resource_id,
                **content,
            )
            .on_conflict_do_update(
                index_elements=["instance_id", "resource_type", "resource_id"],
                set_=content,
                where=FederationOutboxRow.version <= event.version,
            )
        )
    await wake_after_commit(session)


async def enqueue_decline(
    session: AsyncSession,
    *,
    instance_id: str,
    resource_type: ResourceType,
    resource_id: str,
    username: str,
) -> None:
    """Tell the owner of a resource, in the caller's transaction, that a person declined it.

    ``username`` is the local person, from ``lock_username``. Never commits. A type
    without an entry in :data:`DECLINE_PATHS` causes no notice.
    """
    if resource_type not in DECLINE_PATHS:
        return
    await session.execute(
        dialect_insert(session, FederationOutboxRow)
        .values(
            instance_id=instance_id,
            # Another type than our own resources, whose IDs the other side knows.
            resource_type=f"{resource_type.value}_decline",
            resource_id=resource_id,
            kind=_DECLINED,
            recipient=username,
            version=1,
            event_id=uuid.uuid4().hex,
            enqueued_at=utc_now(),
            attempts=0,
        )
        .on_conflict_do_nothing()
    )
    await wake_after_commit(session)


class OutboxDelivery:
    """Delivers the outbox, newest state only, at most one request per instance."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        client: FederationHttpClient,
        policy: FederationPolicy,
        *,
        origin: InstanceOrigin,
        **worker_options: Any,
    ) -> None:
        """``worker_options`` go to :class:`InstanceWorker`."""
        self._authority = origin_authority(origin)
        self._session_factory = session_factory
        self._client = client
        self._policy = policy
        self.worker = InstanceWorker(
            session_factory=session_factory,
            backoff=OUTBOX_BACKOFF,
            due=self._due,
            step=self._deliver_next,
            **worker_options,
        )

    async def _due(self) -> Sequence[Instance]:
        state = await self._policy.read()
        if not state.active:
            return []
        async with self._session_factory() as session:
            rows = await session.execute(
                select(FederationInstanceRow.instance_id, FederationInstanceRow.origin).where(
                    OUTBOX_BACKOFF.is_over(utc_now()),
                    exists().where(
                        FederationOutboxRow.instance_id == FederationInstanceRow.instance_id
                    ),
                )
            )
        due = [Instance(row.instance_id, InstanceOrigin(row.origin)) for row in rows]
        return [instance for instance in due if state.active_toward(instance.origin)]

    async def _deliver_next(self, instance: Instance) -> bool:
        # Asked before every request, so a block also stops a delivery run in progress.
        if not await self._policy.is_active_toward(instance.origin):
            return False
        async with self._session_factory() as session:
            row = await session.scalar(
                select(FederationOutboxRow)
                .where(FederationOutboxRow.instance_id == instance.instance_id)
                # An event that failed goes behind the others, so it cannot hold them up.
                .order_by(FederationOutboxRow.attempts, FederationOutboxRow.enqueued_at)
                .limit(1)
            )
        if row is None:
            return False
        if row.kind == _DECLINED:
            return await self._deliver_decline(instance, row)
        event = FederationEvent(
            event_id=row.event_id,
            kind=EventKind(row.kind),
            resource_type=ResourceType(row.resource_type),
            resource_id=row.resource_id,
            recipient=row.recipient,
            version=row.version,
        )
        try:
            answer = await self._client.request(
                instance.origin,
                "POST",
                EVENTS_PATH,
                subject=INSTANCE_SUBJECT,
                body=event.model_dump_json().encode(),
                headers={"Content-Type": "application/json"},
                max_response_bytes=_MAX_ANSWER_BYTES,
            )
        except FederationUnreachableError:
            await self._failed(instance, row, "unreachable")
            return False
        # Only the events route answers 202, and only once the event is stored there. Any
        # other success comes from something in between, such as a maintenance page.
        if answer.status == 202:
            await self._settle(instance, row, "delivered")
            return True
        if answer.status == 400 and _refuses_event(answer.body):
            # The other side will never accept this event, for example because it does
            # not know the resource type yet. Repeating it would only delay the rest.
            logger.warning(
                "Another instance refused an event",
                extra={
                    "extra_data": {
                        "instance": instance.origin,
                        "event_id": row.event_id,
                        "resource_type": row.resource_type,
                    }
                },
            )
            await self._settle(instance, row, "refused")
            return True
        await self._failed(instance, row, f"http_{answer.status}")
        return False

    async def _deliver_decline(self, instance: Instance, row: FederationOutboxRow) -> bool:
        resource_type = ResourceType(row.resource_type.removesuffix("_decline"))
        assert row.recipient is not None
        try:
            answer = await self._client.request(
                instance.origin,
                "POST",
                DECLINE_PATHS[resource_type].format(id=row.resource_id),
                subject=FederatedHandle(row.recipient, self._authority),
                max_response_bytes=_MAX_ANSWER_BYTES,
            )
        except FederationUnreachableError:
            await self._failed(instance, row, "unreachable")
            return False
        # A 404 also comes from an instance that has federation off for the moment.
        if answer.status != 200:
            await self._failed(instance, row, f"http_{answer.status}")
            return False
        await self._settle(instance, row, "delivered")
        return True

    async def _settle(self, instance: Instance, row: FederationOutboxRow, outcome: str) -> None:
        async with self._session_factory() as session:
            await OUTBOX_BACKOFF.clear(session, instance.instance_id, contact_at=utc_now())
            await session.execute(delete(FederationOutboxRow).where(_is_same_event(row)))
            await session.commit()
        OUTBOX_EVENTS.labels(outcome=outcome).inc()

    async def _failed(self, instance: Instance, row: FederationOutboxRow, error: str) -> None:
        """Back off, and give up on old events that had their chance.

        That is all of them once the instance failed for as long as an event lives, and
        otherwise one that failed often itself while others were accepted. Events that
        only waited, because federation was off or the instance blocked, are kept.
        """
        now = utc_now()
        too_old = now - EVENT_LIFETIME
        failing_since = (
            select(FederationInstanceRow.outbox_failing_since)
            .where(FederationInstanceRow.instance_id == instance.instance_id)
            .scalar_subquery()
        )
        async with self._session_factory() as session:
            await OUTBOX_BACKOFF.extend(session, instance.instance_id, error, now)
            await session.execute(
                update(FederationOutboxRow)
                .where(_is_same_event(row))
                .values(attempts=FederationOutboxRow.attempts + 1)
            )
            # A row that is locked is being replaced, so it is not too old any more, and
            # waiting for it could deadlock with a caller that replaces several.
            expired = (
                await session.scalars(
                    select(FederationOutboxRow)
                    .where(
                        FederationOutboxRow.instance_id == instance.instance_id,
                        FederationOutboxRow.enqueued_at < too_old,
                        or_(
                            failing_since < too_old,
                            FederationOutboxRow.attempts >= _ENOUGH_ATTEMPTS,
                        ),
                    )
                    .with_for_update(skip_locked=True)
                )
            ).all()
            for old in expired:
                await session.delete(old)
            await session.commit()
        OUTBOX_EVENTS.labels(outcome="failed").inc()
        if expired:
            OUTBOX_EVENTS.labels(outcome="expired").inc(len(expired))
            logger.warning(
                "Gave up on events that another instance did not accept",
                extra={"extra_data": {"instance": instance.origin, "events": len(expired)}},
            )


def _refuses_event(body: bytes) -> bool:
    """Tell the refusal of the events route from a 400 that something in between sent."""
    try:
        error = load_json_object(body).get("error")
    except ValueError:
        return False
    return isinstance(error, dict) and error.get("code") == INVALID_EVENT_CODE


def _is_same_event(row: FederationOutboxRow) -> ColumnElement[bool]:
    """Match the row only while it still holds the event that was sent."""
    return and_(
        FederationOutboxRow.instance_id == row.instance_id,
        FederationOutboxRow.resource_type == row.resource_type,
        FederationOutboxRow.resource_id == row.resource_id,
        FederationOutboxRow.event_id == row.event_id,
    )
