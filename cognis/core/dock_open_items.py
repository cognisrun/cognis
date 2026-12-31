"""The dashboard dock's open items: one list per person and dock scope, shared by their devices.

The main dashboard and every project dashboard keep their own list of open items
(chats, agents' main chats, tasks, schedules, documents). Every device of the person
shows the same list; where a window sits, its size and whether it is minimized stay
on each device. Devices and agents change a list only through operations on one item
(open, touch, close), never by writing the whole list, so two devices never undo
each other's change. Each operation locks the person's row first, so concurrent
operations apply one after the other, the cap and its least-recently-active eviction
included. Items are owner-only and must be readable when added and when listed; an
item that became unreadable drops out of the list without an error. Every committed
change is announced to the person's pages, which re-read the list.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, cast

import sqlalchemy as sa
from pydantic import TypeAdapter, ValidationError
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from cognis.api.models import (
    MAX_DOCK_OPEN_ITEMS,
    DockOpenItem,
    DockOpenItemKey,
    DockOpenItemKind,
    DockOpenItemsResponse,
)
from cognis.core.agent_direct import is_agent_direct_context
from cognis.core.events import Event, EventBus, EventType
from cognis.core.project_access import can_read_task, resolve_project_role_by_id
from cognis.core.user_preferences import usable_dock_items
from cognis.store.federation_models import FederationInboundItemRow
from cognis.store.models import (
    Agent,
    ArtifactRecordRow,
    Conversation,
    DockOpenItemRow,
    DockOpenItemScopeRow,
    Schedule,
    Task,
    User,
)

_ITEM = TypeAdapter(DockOpenItemKey)
DASHBOARD_SCOPE = "dashboard"


class DockOpenItemError(ValueError):
    """An item the dock cannot hold: not of the form ``<kind>:<id>``."""


class DockOpenItemNotFoundError(LookupError):
    """The item or the project is missing or not the person's to read; both look the same."""


class DockOpenItemForbiddenError(PermissionError):
    """The account cannot keep open items: missing or inactive."""


def validate_open_item(value: str) -> tuple[DockOpenItemKind, str]:
    """Return the item's kind and id, or raise :class:`DockOpenItemError` naming the form."""
    try:
        item = _ITEM.validate_python(value)
    except ValidationError as exc:
        raise DockOpenItemError(
            f"Invalid open item {value!r}: use conversation:, agent:, task:, schedule:, "
            "artifact:, deliverable: or shared: followed by its id"
        ) from exc
    kind, _, item_id = item.partition(":")
    return cast(DockOpenItemKind, kind), item_id


def _scope(project_id: str | None) -> str:
    return f"project:{project_id}" if project_id else DASHBOARD_SCOPE


class DockOpenItemsService:
    """Reads and changes a person's open items and announces every change to their pages."""

    def __init__(
        self, session_factory: Callable[[], AsyncSession], event_bus: EventBus | None
    ) -> None:
        self._session_factory = session_factory
        self._event_bus = event_bus
        self.cluster_signals: Any = None

    async def list(self, user_email: str, project_id: str | None = None) -> DockOpenItemsResponse:
        """The scope's readable open items, most recently active first, with the list's revision."""
        scope = _scope(project_id)
        async with self._session_factory() as session:
            await _require_scope(session, user_email, project_id)
            # Read under a share lock on the list head, so the revision names exactly this list.
            revision = await session.scalar(
                sa.select(DockOpenItemScopeRow.revision)
                .where(
                    DockOpenItemScopeRow.user_email == user_email,
                    DockOpenItemScopeRow.scope == scope,
                )
                .with_for_update(read=True)
            )
            items = await _readable_items(session, user_email, scope)
        return DockOpenItemsResponse(project_id=project_id, revision=revision or 0, items=items)

    async def open(
        self, user_email: str, item: str, project_id: str | None = None
    ) -> DockOpenItemsResponse:
        """Add ``item`` to the scope, or move it to most recent; a full scope drops its least recent item."""
        return await self._change(user_email, item, project_id, "open")

    async def touch(
        self, user_email: str, item: str, project_id: str | None = None
    ) -> DockOpenItemsResponse:
        """Mark an open item as just used; an item that is not open stays closed."""
        return await self._change(user_email, item, project_id, "touch")

    async def close(
        self, user_email: str, item: str, project_id: str | None = None
    ) -> DockOpenItemsResponse:
        """Remove ``item`` from the scope on every device."""
        return await self._change(user_email, item, project_id, "close")

    async def _change(
        self,
        user_email: str,
        item: str,
        project_id: str | None,
        action: Literal["open", "touch", "close"],
    ) -> DockOpenItemsResponse:
        kind, item_id = validate_open_item(item)
        scope = _scope(project_id)
        async with self._session_factory() as session:
            user = await session.get(User, user_email)
            if user is None or not user.is_active:
                raise DockOpenItemForbiddenError("This account cannot keep open items")
            await _require_scope(session, user_email, project_id)
            # The list head's row lock orders every operation on this list (other devices,
            # agents): the recency, the count and the eviction below see each other's commits.
            # Creating the head first also takes SQLite's write lock, which ignores FOR UPDATE.
            await session.execute(
                _insert(session)
                .values(user_email=user_email, scope=scope, revision=0)
                .on_conflict_do_nothing(index_elements=["user_email", "scope"])
            )
            head = await session.scalar(
                sa.select(DockOpenItemScopeRow)
                .where(
                    DockOpenItemScopeRow.user_email == user_email,
                    DockOpenItemScopeRow.scope == scope,
                )
                .with_for_update()
            )
            assert head is not None
            now = await _next_activity(session, user_email, scope)
            key = (
                DockOpenItemRow.user_email == user_email,
                DockOpenItemRow.scope == scope,
                DockOpenItemRow.kind == kind,
                DockOpenItemRow.item_id == item_id,
            )
            changed = False
            if action == "close":
                changed = bool(
                    _rowcount(await session.execute(sa.delete(DockOpenItemRow).where(*key)))
                )
            elif action == "touch":
                changed = bool(
                    _rowcount(
                        await session.execute(
                            sa.update(DockOpenItemRow).where(*key).values(last_active_at=now)
                        )
                    )
                )
            else:
                if not await _readable(session, user_email, [(kind, item_id)]):
                    raise DockOpenItemNotFoundError(f"{item} is not something you can open")
                existing = await session.scalar(sa.select(DockOpenItemRow).where(*key))
                if existing is not None:
                    existing.last_active_at = now
                else:
                    session.add(
                        DockOpenItemRow(
                            user_email=user_email,
                            scope=scope,
                            kind=kind,
                            item_id=item_id,
                            opened_at=now,
                            last_active_at=now,
                        )
                    )
                await session.flush()
                await _evict_beyond_cap(session, user_email, scope)
                changed = True
            if changed:
                head.revision += 1
            revision = head.revision
            items = await _readable_items(session, user_email, scope)
            # Committed either way: the head row is created once and held until here.
            await session.commit()
        if changed:
            await self.publish_change(user_email)
        return DockOpenItemsResponse(project_id=project_id, revision=revision, items=items)

    async def publish_change(self, user_email: str) -> None:
        """Tell the person's open pages to re-read their open items; call after commit."""
        if self._event_bus is not None:
            await self._event_bus.publish(
                Event(type=EventType.DOCK_OPEN_ITEMS_CHANGED, data={"user_email": user_email})
            )
        if self.cluster_signals is not None:
            from cognis.core.cluster_signals import ClusterSignalKind, ClusterSignalScope

            await self.cluster_signals.publish(
                ClusterSignalKind.DOCK_OPEN_ITEMS_CHANGED,
                scope=ClusterSignalScope(owner_token=self.cluster_signals.owner_token(user_email)),
                revision=uuid.uuid4().hex,
            )


def _rowcount(result: Any) -> int:
    return int(getattr(result, "rowcount", 0) or 0)


def _insert(session: AsyncSession) -> Any:
    """An insert of a list head in the session's dialect, for its ON CONFLICT clause."""
    if session.get_bind().dialect.name == "postgresql":
        return postgresql_insert(DockOpenItemScopeRow)
    return sqlite_insert(DockOpenItemScopeRow)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


async def _next_activity(session: AsyncSession, user_email: str, scope: str) -> datetime:
    """Now, but never before the list's latest activity: recency follows the order operations commit in."""
    now = datetime.now(UTC)
    latest = await session.scalar(
        sa.select(sa.func.max(DockOpenItemRow.last_active_at)).where(
            DockOpenItemRow.user_email == user_email, DockOpenItemRow.scope == scope
        )
    )
    if latest is not None and _aware(latest) >= now:
        return _aware(latest) + timedelta(microseconds=1)
    return now


async def _require_scope(session: AsyncSession, user_email: str, project_id: str | None) -> None:
    """A project's open items need a role on the project; missing and forbidden look the same."""
    if project_id is None:
        return
    _project, resolution = await resolve_project_role_by_id(session, project_id, user_email)
    if resolution.role is None:
        raise DockOpenItemNotFoundError("Project not found")


async def _evict_beyond_cap(session: AsyncSession, user_email: str, scope: str) -> None:
    """Drop the least recently active items beyond the cap."""
    keep = (
        sa.select(DockOpenItemRow.kind, DockOpenItemRow.item_id)
        .where(DockOpenItemRow.user_email == user_email, DockOpenItemRow.scope == scope)
        .order_by(DockOpenItemRow.last_active_at.desc(), DockOpenItemRow.opened_at.desc())
    )
    rows = (await session.execute(keep)).all()
    for kind, item_id in rows[MAX_DOCK_OPEN_ITEMS:]:
        await session.execute(
            sa.delete(DockOpenItemRow).where(
                DockOpenItemRow.user_email == user_email,
                DockOpenItemRow.scope == scope,
                DockOpenItemRow.kind == kind,
                DockOpenItemRow.item_id == item_id,
            )
        )


async def _readable_items(session: AsyncSession, user_email: str, scope: str) -> list[DockOpenItem]:
    rows = list(
        await session.scalars(
            sa.select(DockOpenItemRow)
            .where(DockOpenItemRow.user_email == user_email, DockOpenItemRow.scope == scope)
            .order_by(DockOpenItemRow.last_active_at.desc(), DockOpenItemRow.opened_at.desc())
        )
    )
    details = await _readable(
        session, user_email, [(cast(DockOpenItemKind, row.kind), row.item_id) for row in rows]
    )
    items: list[DockOpenItem] = []
    for row in rows:
        detail = details.get((row.kind, row.item_id))
        if detail is None:
            continue
        items.append(
            DockOpenItem(
                item=f"{row.kind}:{row.item_id}",
                kind=cast(DockOpenItemKind, row.kind),
                id=row.item_id,
                opened_at=row.opened_at,
                last_active_at=row.last_active_at,
                **detail,
            )
        )
    return items


async def _readable(
    session: AsyncSession, user_email: str, items: list[tuple[DockOpenItemKind, str]]
) -> dict[tuple[str, str], dict[str, Any]]:
    """What each readable item shows on a device that did not open it, by (kind, id).

    Agents and conversations follow the dock pins' rule; tasks, schedules and
    documents the read check of their own API.
    """
    ids: dict[str, list[str]] = {}
    for kind, item_id in items:
        ids.setdefault(kind, []).append(item_id)
    found: dict[tuple[str, str], dict[str, Any]] = {}
    pinnable = [f"{kind}:{item_id}" for kind, item_id in items if kind in ("agent", "conversation")]
    usable = await usable_dock_items(session, user_email, pinnable) if pinnable else set()
    if ids.get("conversation"):
        for row in await session.scalars(
            sa.select(Conversation).where(Conversation.conversation_id.in_(ids["conversation"]))
        ):
            if f"conversation:{row.conversation_id}" in usable:
                found[("conversation", row.conversation_id)] = {
                    "title": row.title,
                    "agent_id": row.agent_id,
                    "main_chat": is_agent_direct_context(row.context_type, row.context_data),
                }
    if ids.get("agent"):
        for agent in await session.scalars(
            sa.select(Agent).where(Agent.agent_id.in_(ids["agent"]))
        ):
            if f"agent:{agent.agent_id}" in usable:
                found[("agent", agent.agent_id)] = {
                    "title": agent.display_name or agent.name,
                    "agent_id": agent.agent_id,
                }
    if ids.get("task"):
        for task in await session.scalars(sa.select(Task).where(Task.task_id.in_(ids["task"]))):
            if await can_read_task(session, task, user_email):
                found[("task", task.task_id)] = {"title": task.title, "agent_id": task.agent_id}
    if ids.get("schedule"):
        for schedule in await session.scalars(
            sa.select(Schedule).where(
                Schedule.schedule_id.in_(ids["schedule"]), Schedule.created_by == user_email
            )
        ):
            found[("schedule", schedule.schedule_id)] = {
                "title": schedule.name,
                "agent_id": schedule.agent_id,
            }
    if ids.get("artifact"):
        from cognis.store.content_liveness import artifact_row_is_live
        from cognis.store.document_people import person_may_read_document

        for artifact in await session.scalars(
            sa.select(ArtifactRecordRow).where(ArtifactRecordRow.artifact_id.in_(ids["artifact"]))
        ):
            # The reader's own rule: a live revision that has not expired, and the person may read it.
            expires_at = getattr(artifact, "expires_at", None)
            if (
                artifact_row_is_live(artifact)
                and (expires_at is None or _aware(expires_at) > datetime.now(UTC))
                and await person_may_read_document(session, artifact, user_email)
            ):
                found[("artifact", artifact.artifact_id)] = {"title": artifact.filename}
    if ids.get("shared"):
        # Whether the owner still shares it is asked when it opens; its page then says so.
        for shared in await session.scalars(
            sa.select(FederationInboundItemRow).where(
                FederationInboundItemRow.item_id.in_(ids["shared"]),
                FederationInboundItemRow.recipient_email == user_email,
                FederationInboundItemRow.kind == "document",
                FederationInboundItemRow.status == "accepted",
            )
        ):
            found[("shared", shared.item_id)] = {"title": shared.title}
    if ids.get("deliverable"):
        from cognis.core.deliverable_reads import readable_deliverables

        # The detail read of a document window: owner, reference and project reads alike.
        reads = await readable_deliverables(
            session, ids["deliverable"], user_email, allow_unscoped_ref=True
        )
        for deliverable_id, read in reads.items():
            found[("deliverable", deliverable_id)] = {"title": read.row.title}
    return found
