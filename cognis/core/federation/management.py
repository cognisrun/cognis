"""What administrators see and change about federation (spec section 5.3)."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from pydantic import BaseModel
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.api.common import api_exception
from cognis.core.federation.discovery import DiscoveryDocument
from cognis.core.federation.identity import (
    InstanceOrigin,
    InvalidIdentityError,
    canonicalize_origin,
)
from cognis.core.federation.key_rotation import (
    PLAN,
    KeyRotationRefusedError,
    KeyRotationStatus,
)
from cognis.core.federation.policy import (
    BLOCKED_INSTANCES_KEY,
    MODE_KEY,
    TRUSTED_INSTANCES_KEY,
    FederationPolicy,
)
from cognis.core.federation.service import FederationService
from cognis.core.federation.workers import wake_after_commit
from cognis.core.management_access import ManagementActor
from cognis.core.settings_management import SettingsManagement
from cognis.store.federation_models import (
    FederationDirectoryEntryRow,
    FederationInboundSyncRow,
    FederationInstanceRow,
    FederationOutboxRow,
)
from cognis.store.queries import get_setting

MAX_LISTED = 200


class InstanceSummary(BaseModel):
    """One known instance."""

    origin: str
    active: bool
    trusted: bool
    blocked: bool
    last_contact_at: datetime
    last_error: str | None
    last_error_at: datetime | None
    outbox_backlog: int
    intake_backlog: int
    # Its shares that were not stored, because too many waited for the same person.
    dropped_items: int


class InstanceDetail(InstanceSummary):
    """One known instance with everything observed about it."""

    first_contact_at: datetime
    software_version: str | None
    federation_api_versions: list[int]
    key_ids: list[str]
    # The copy of the people that it lists for the people search here. Null and 0 without one:
    # both instances have to trust each other. It is read every hour.
    directory_read_at: datetime | None
    directory_people: int
    # Consecutive failures, since when, and when the next attempt is due.
    outbox_failures: int
    outbox_failing_since: datetime | None
    outbox_retry_at: datetime | None
    intake_failures: int
    intake_failing_since: datetime | None
    intake_retry_at: datetime | None


class KeyRotationAnswer(BaseModel):
    """What a request to rotate the signing key did, and the key set after it."""

    preview: bool
    started: bool
    message: str
    active_key_id: str | None
    key_ids: list[str]
    key_rotation: KeyRotationStatus | None


_BACKLOGS = tuple(
    select(func.count())
    .where(table.instance_id == FederationInstanceRow.instance_id)
    .correlate(FederationInstanceRow)
    .scalar_subquery()
    for table in (FederationOutboxRow, FederationInboundSyncRow)
)


@dataclass(frozen=True, slots=True)
class FederationManagement:
    """Admin operations. Policy changes are ordinary settings writes."""

    session_factory: async_sessionmaker[AsyncSession]
    policy: FederationPolicy
    settings: SettingsManagement

    async def list_instances(self, *, limit: int, offset: int) -> list[InstanceSummary]:
        """List known instances, the most recent contact first."""
        rows = await self._read(
            select(FederationInstanceRow, *_BACKLOGS)
            .order_by(
                FederationInstanceRow.last_contact_at.desc(), FederationInstanceRow.instance_id
            )
            .limit(min(limit, MAX_LISTED))
            .offset(offset)
        )
        return [InstanceSummary(**summary) for _, summary in rows]

    async def instance_detail(self, value: str) -> InstanceDetail:
        """Describe one known instance."""
        rows = await self._read(
            select(FederationInstanceRow, *_BACKLOGS).where(
                FederationInstanceRow.origin == _origin(value)
            )
        )
        if not rows:
            raise api_exception(404, "not_found", "There was no contact with this instance yet")
        [(row, summary)] = rows
        async with self.session_factory() as session:
            listed = await session.scalar(
                select(func.count()).where(
                    FederationDirectoryEntryRow.instance_id == row.instance_id
                )
            )
        document = DiscoveryDocument.model_validate(row.discovery) if row.discovery else None
        return InstanceDetail(
            **summary,
            first_contact_at=row.created_at,
            software_version=document.software.version if document else None,
            federation_api_versions=document.federation_api_versions if document else [],
            key_ids=[key.kid for key in document.keys] if document else [],
            directory_read_at=row.directory_read_at,
            directory_people=listed or 0,
            outbox_failures=row.outbox_failures,
            outbox_failing_since=row.outbox_failing_since,
            outbox_retry_at=row.outbox_retry_at,
            intake_failures=row.intake_failures,
            intake_failing_since=row.intake_failing_since,
            intake_retry_at=row.intake_retry_at,
        )

    async def _read(self, statement: Any) -> list[tuple[FederationInstanceRow, dict[str, Any]]]:
        state = await self.policy.read()
        async with self.session_factory() as session:
            rows = (await session.execute(statement)).all()
        return [
            (
                row,
                {
                    "origin": row.origin,
                    "active": state.active_toward(InstanceOrigin(row.origin)),
                    "trusted": row.origin in state.trusted,
                    "blocked": row.origin in state.blocked,
                    "last_contact_at": row.last_contact_at,
                    "last_error": row.last_error,
                    "last_error_at": row.last_error_at,
                    "outbox_backlog": outbox,
                    "intake_backlog": intake,
                    "dropped_items": row.dropped_items,
                },
            )
            for row, outbox, intake in rows
        ]

    async def retry_delivery(self, value: str) -> InstanceDetail:
        """End the backoff toward one instance, in both directions."""
        origin = _origin(value)
        async with self.session_factory() as session:
            instance_id = await session.scalar(
                update(FederationInstanceRow)
                .where(FederationInstanceRow.origin == origin)
                .values(
                    outbox_failures=0,
                    outbox_retry_at=None,
                    # The time of failures starts again too. Otherwise the next failure
                    # would count a block that has just ended, and give up on old events.
                    outbox_failing_since=None,
                    intake_failures=0,
                    intake_retry_at=None,
                    intake_failing_since=None,
                )
                .returning(FederationInstanceRow.instance_id)
            )
            await session.execute(
                update(FederationInboundSyncRow)
                .where(FederationInboundSyncRow.instance_id == instance_id)
                .values(failures=0, retry_at=None)
            )
            await wake_after_commit(session)
            await session.commit()
        return await self.instance_detail(origin)

    async def set_mode(self, actor: ManagementActor, mode: str, *, preview: bool) -> Any:
        """Choose who may federate."""
        return await self.settings.put(
            key=MODE_KEY, value=mode, updated_by=actor.email, preview=preview
        )

    async def set_trusted(
        self, actor: ManagementActor, value: str, trusted: bool, *, preview: bool
    ) -> Any:
        """Add an instance to the trusted ones, or remove it."""
        return await self._set_listed(actor, TRUSTED_INSTANCES_KEY, value, trusted, preview)

    async def set_blocked(
        self, actor: ManagementActor, value: str, blocked: bool, *, preview: bool
    ) -> Any:
        """Block an instance, or unblock it. A block wins over trust."""
        return await self._set_listed(actor, BLOCKED_INSTANCES_KEY, value, blocked, preview)

    async def _set_listed(
        self, actor: ManagementActor, key: str, value: str, listed: bool, preview: bool
    ) -> Any:
        origin = _origin(value)
        async with self.session_factory() as session:
            row = await get_setting(session, key)
        current: Any = row.value if row is not None else []
        others = [item for item in current if item != origin]
        # The precondition keeps a concurrent change of the same list; the caller gets a
        # conflict and repeats the operation.
        return await self.settings.put(
            key=key,
            value=[*others, origin] if listed else others,
            updated_by=actor.email,
            expected_updated_at=row.updated_at.isoformat() if row is not None else None,
            preview=preview,
        )


async def rotate_key(federation: FederationService, *, preview: bool) -> KeyRotationAnswer:
    """Start replacing this instance's signing key. The other steps follow by themselves."""
    if federation.runtime is None:
        raise api_exception(
            409,
            "federation_unavailable",
            "This deployment cannot federate, so there is no key to replace "
            f"({federation.policy.deployment_problem})",
        )
    try:
        possible = await asyncio.to_thread(federation.runtime.key_rotator.start, preview=preview)
    except KeyRotationRefusedError as exc:
        raise api_exception(409, exc.code, str(exc)) from None
    status = await federation.status()
    if possible:
        message = PLAN
    elif status.key_rotation is not None and status.key_rotation.automatic:
        message = "A rotation is running already. Nothing was changed."
    else:
        message = (
            "The key set has more than one key, so a rotation by hand has not ended. Nothing "
            "was changed. Finish it first; next_step says how."
        )
    return KeyRotationAnswer(
        preview=preview,
        started=possible and not preview,
        message=message,
        active_key_id=status.active_key_id,
        key_ids=status.key_ids,
        key_rotation=status.key_rotation,
    )


def _origin(value: str) -> InstanceOrigin:
    try:
        return canonicalize_origin(value)
    except InvalidIdentityError:
        raise api_exception(
            400, "validation_error", "Give the instance's origin, like https://cognis.example.org"
        ) from None
