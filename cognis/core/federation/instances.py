"""Durable observations about other instances (spec section 14.4).

They never decide trust. The table is bounded, because one owner of a wildcard domain
can prove any number of instances.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy import (
    ColumnElement,
    CursorResult,
    Table,
    delete,
    exists,
    func,
    or_,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.federation.discovery import DiscoveryDocument
from cognis.core.federation.identity import InstanceOrigin
from cognis.core.federation.key_source import DiscoveryRecord
from cognis.logging import get_logger
from cognis.store.federation_models import (
    AgentAccessKeyRow,
    ExternalAgentRow,
    FederationInstanceRow,
    FederationLoginCodeRow,
)
from cognis.store.models import Base, PackageVersionRow

logger = get_logger(__name__)

MAX_INSTANCES = 10_000
RETENTION = timedelta(days=30)
# An instance often sends several requests at once; the date is written once a minute.
_CONTACT_PRECISION = timedelta(minutes=1)
_REMOVAL_BATCH = 500
_FIRST_CONTACT_LOCK = "cognis_federation_first_contact"

_INSTANCES = cast(Table, FederationInstanceRow.__table__)


def utc_now() -> datetime:
    """The clock that dates rows of the federation tables."""
    return datetime.now(UTC)


def as_utc(value: datetime) -> datetime:
    """Return a stored date with its zone, which SQLite leaves out."""
    return value if value.tzinfo else value.replace(tzinfo=UTC)


def dialect_insert(session: AsyncSession, table: Any) -> Any:
    """Return an INSERT that supports ON CONFLICT on either database."""
    if session.get_bind().dialect.name == "postgresql":
        return postgresql_insert(table)
    return sqlite_insert(table)


def affected_rows(result: Any) -> int:
    """Return how many rows an UPDATE or DELETE changed."""
    return cast("CursorResult[Any]", result).rowcount


class InstanceStore:
    """The ``federation_instances`` table. Also the durable :class:`DiscoveryStore`."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        max_instances: int = MAX_INSTANCES,
        now: Callable[[], datetime] = utc_now,
    ) -> None:
        """``max_instances`` bounds the rows that other instances can cause."""
        self._session_factory = session_factory
        self._max_instances = max_instances
        self._now = now

    async def load(self, origin: InstanceOrigin) -> DiscoveryRecord | None:
        """Return the stored discovery record, however old."""
        async with self._session_factory() as session:
            row = (
                await session.execute(
                    select(
                        FederationInstanceRow.discovery, FederationInstanceRow.discovery_fetched_at
                    ).where(FederationInstanceRow.origin == origin)
                )
            ).one_or_none()
        if row is None or row.discovery_fetched_at is None:
            return None
        return DiscoveryRecord(
            DiscoveryDocument.model_validate(row.discovery), row.discovery_fetched_at
        )

    async def replace(self, stored: DiscoveryRecord | None, record: DiscoveryRecord) -> None:
        """Store the record if the origin still has ``stored``, or still has none.

        At the limit a new instance is not stored. The process cache serves it, and
        :func:`ensure_instance` admits it once something here refers to it.
        """
        origin = record.document.origin
        values = {
            "discovery": record.document.model_dump(mode="json"),
            "discovery_fetched_at": record.fetched_at,
        }
        async with self._session_factory() as session:
            if stored is not None:
                await session.execute(
                    update(FederationInstanceRow)
                    .where(
                        FederationInstanceRow.origin == origin,
                        FederationInstanceRow.discovery_fetched_at == stored.fetched_at,
                    )
                    .values(**values)
                )
            elif not await self._store_first(session, origin, values):
                return  # Leaving the session undoes the insert.
            await session.commit()

    async def _store_first(
        self, session: AsyncSession, origin: InstanceOrigin, values: dict[str, Any]
    ) -> bool:
        """Write an origin's first document. False when that needs a row over the limit."""
        row = {**_new_row(origin, self._now()), **values}
        written = await session.scalar(
            dialect_insert(session, FederationInstanceRow)
            .values(**row)
            .on_conflict_do_update(
                index_elements=["origin"],
                set_=values,
                where=FederationInstanceRow.discovery_fetched_at.is_(None),
            )
            .returning(FederationInstanceRow.instance_id)
        )
        if written != row["instance_id"]:
            return True  # The origin had a row already.
        # One new row at a time from here, so the count is exact. The insert comes first,
        # because it can wait for another transaction, and nobody may wait for that wait.
        if session.get_bind().dialect.name == "postgresql":
            lock = func.pg_advisory_xact_lock(func.hashtext(_FIRST_CONTACT_LOCK))
            await session.execute(select(lock))
        count = await session.scalar(select(func.count()).select_from(FederationInstanceRow))
        return (count or 0) <= self._max_instances

    async def record_contact(self, origin: InstanceOrigin) -> None:
        """Remember that a request from the instance was verified just now."""
        now = self._now()
        async with self._session_factory() as session:
            await session.execute(
                update(FederationInstanceRow)
                .where(
                    FederationInstanceRow.origin == origin,
                    FederationInstanceRow.last_contact_at < now - _CONTACT_PRECISION,
                )
                .values(last_contact_at=now)
            )
            await session.commit()

    async def remove_forgotten(self) -> int:
        """Delete instances without contact for 30 days that nothing refers to."""
        forgotten = (
            FederationInstanceRow.last_contact_at < self._now() - RETENTION,
            *unreferenced(_INSTANCES.c.instance_id),
        )
        removed, selected = 0, _REMOVAL_BATCH
        while selected == _REMOVAL_BATCH:
            async with self._session_factory() as session:
                # The lock keeps new references out. The DELETE looks again, for those
                # that were committed before the lock was granted.
                ids = await session.scalars(
                    select(FederationInstanceRow.instance_id)
                    .where(*forgotten)
                    .limit(_REMOVAL_BATCH)
                    .with_for_update(skip_locked=True)
                )
                batch = ids.all()
                result = await session.execute(
                    delete(FederationInstanceRow)
                    .where(FederationInstanceRow.instance_id.in_(batch), *forgotten)
                    .execution_options(synchronize_session=False)
                )
                await session.commit()
            selected = len(batch)
            removed += affected_rows(result)
        if removed:
            logger.info(
                "Removed federation instances without recent contact",
                extra={"extra_data": {"instances": removed}},
            )
        return removed


async def ensure_instance(session: AsyncSession, origin: InstanceOrigin) -> str:
    """Return the instance's ID for a record that is about to refer to it.

    Runs in the caller's transaction, which must create that record, and never commits.
    The limit does not apply, because only a local decision, such as a share, leads
    here. Call it only for an instance that proved its identity or answered a call.
    """
    now = utc_now()
    instance_id = await session.scalar(
        dialect_insert(session, FederationInstanceRow)
        .values(**_new_row(origin, now))
        # An update, not a no-op, so that it waits for a concurrent removal.
        .on_conflict_do_update(index_elements=["origin"], set_={"last_contact_at": now})
        .returning(FederationInstanceRow.instance_id)
    )
    return cast(str, instance_id)


async def has_federated(session: AsyncSession) -> bool:
    """Whether this instance ever worked with anybody elsewhere, as far as its records tell.

    Without a key it takes on nothing new, but what it accepted before still has to end. Add
    here every table with such work whose rows can be there without a row of an instance.
    """
    found = await session.scalar(
        select(
            or_(
                # Principals, and with them grants, items and tasks of agents, refer to one.
                exists(select(FederationInstanceRow.instance_id)),
                # Tasks of programs refer to a key, and pushes to such a task.
                exists(select(AgentAccessKeyRow.access_key_id)),
                exists(select(ExternalAgentRow.external_agent_id)),
                exists(select(FederationLoginCodeRow.code_hash)),
                exists(
                    select(PackageVersionRow.package_id).where(
                        PackageVersionRow.source == "federated"
                    )
                ),
            )
        )
    )
    return bool(found)


def _new_row(origin: InstanceOrigin, now: datetime) -> dict[str, Any]:
    return {
        "instance_id": f"fin_{uuid.uuid4().hex}",
        "origin": origin,
        "created_at": now,
        "last_contact_at": now,
        "outbox_failures": 0,
        "intake_failures": 0,
    }


def unreferenced(parent: ColumnElement[str]) -> list[ColumnElement[bool]]:
    """Match rows that no row of any table refers to, also in tables added later."""
    return [
        ~exists().where(key.parent == parent).correlate(key.column.table)
        for table in Base.metadata.tables.values()
        for key in table.foreign_keys
        if key.column is parent
    ]
