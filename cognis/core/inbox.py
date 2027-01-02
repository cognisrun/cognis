"""Informational inbox ownership and post-commit delivery.

Producers stage rows in the same transaction as the operation they describe.
Read state is monotonic and recipient-scoped. Realtime and push are best-effort
post-commit hints; the database inbox is authoritative on reconnect and refresh.

System notices are the problem-plus-fix channel: a typed :class:`SystemNotice`
with a closed kind, a severity and a dedupe key. One notice per person and key
exists; repeating an open one changes nothing visible, the owner resolves it when
the problem is gone, and a later occurrence reopens it as new. A notice for the
``admins`` audience exists only while its recipient is an active admin: every read
(list, unread count, push, Fix it) checks the current role.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any, Literal, get_args
from urllib.parse import quote

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import and_, exists, func, or_, select, true, update
from sqlalchemy.dialects.postgresql import insert as postgresql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from cognis.core.events import Event, EventBus, EventType
from cognis.store.models import InboxNotificationRow, User

SystemNoticeKind = Literal[
    "capability.missing",
    "capability.added",
    "hook.disabled",
    "model.update_available",
    "model.updated_automatically",
    "model.retired_migrated",
    "model.retired_unresolved",
    "app.needs_attention",
    "doctor.check_failed",
    "guardrail.denied_unattended",
    "provider.reauthorization_required",
]
SYSTEM_NOTICE_KINDS: frozenset[str] = frozenset(get_args(SystemNoticeKind))
# Notices that report a change that already went well offer no Fix it.
_INFORMATIONAL_KINDS = frozenset(
    {"capability.added", "model.updated_automatically", "model.retired_migrated"}
)
NoticeSeverity = Literal["info", "warning", "critical"]
# Who may see a notice besides its recipient being its owner.
NoticeAudience = Literal["admins"]


def _relative_href(href: str) -> str:
    if (
        not href.startswith("/")
        or href.startswith("//")
        or "\\" in href
        or any(ord(c) < 32 for c in href)
    ):
        raise ValueError("Inbox targets must be app-relative URLs")
    return href


class NoticeSubject(BaseModel):
    """Content-free references to what a notice is about; never arguments or text."""

    model_config = ConfigDict(extra="forbid")

    agent_id: str | None = Field(default=None, max_length=200)
    task_id: str | None = Field(default=None, max_length=200)
    conversation_id: str | None = Field(default=None, max_length=200)
    schedule_id: str | None = Field(default=None, max_length=200)
    package_id: str | None = Field(default=None, max_length=200)
    configuration_id: str | None = Field(default=None, max_length=200)
    executor_id: str | None = Field(default=None, max_length=200)
    provider_id: str | None = Field(default=None, max_length=200)
    route: str | None = Field(default=None, max_length=200)
    model: str | None = Field(default=None, max_length=200)
    capability: str | None = Field(default=None, max_length=200)
    hook: str | None = Field(default=None, max_length=200)
    check_id: str | None = Field(default=None, max_length=200)
    tool_name: str | None = Field(default=None, max_length=200)
    rule_id: str | None = Field(default=None, max_length=200)
    code: str | None = Field(default=None, max_length=200)


class SystemNotice(BaseModel):
    """What an owner emits about a problem the person (or their assistant) can fix.

    Title and body are the owner's own short English facts, never tool output,
    model text or user content. ``dedupe_key`` names the problem, for example
    ``doctor:executor.pod-1.browser`` or ``model-offer:cognis/smart``.
    """

    model_config = ConfigDict(extra="forbid")

    user_email: str
    kind: SystemNoticeKind
    severity: NoticeSeverity
    dedupe_key: str = Field(min_length=1, max_length=200)
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(max_length=2000)
    href: str = "/notifications"
    subject: NoticeSubject = Field(default_factory=NoticeSubject)
    # "admins" for instance problems: hidden once the recipient is no longer an admin.
    audience: NoticeAudience | None = None

    @field_validator("href")
    @classmethod
    def _app_relative(cls, href: str) -> str:
        return _relative_href(href)


class InboxItem(BaseModel):
    """Public, recipient-safe notification projection."""

    notification_id: str
    kind: str
    title: str
    body: str
    href: str
    created_at: datetime
    read_at: datetime | None = None
    severity: NoticeSeverity | None = None
    subject: NoticeSubject | None = None
    resolved_at: datetime | None = None
    occurrence: int = 1
    fix_available: bool = False

    @classmethod
    def from_row(cls, row: InboxNotificationRow) -> InboxItem:
        """Project a durable row without exposing recipient identity."""
        values = {name: getattr(row, name) for name in cls.model_fields if name != "fix_available"}
        # SQLite drops timezone information from TIMESTAMP columns.
        for name in ("created_at", "read_at", "resolved_at"):
            value = values[name]
            if value is not None and value.tzinfo is None:
                values[name] = value.replace(tzinfo=UTC)
        values["occurrence"] = row.occurrence or 1
        return cls(**values, fix_available=notice_fix_available(row))


class InboxPage(BaseModel):
    """Bounded inbox page with an authoritative total unread count."""

    items: list[InboxItem]
    unread_count: int
    next_cursor: str | None = None


def stage_notification(
    session: AsyncSession,
    *,
    user_email: str,
    kind: str,
    title: str,
    body: str,
    href: str,
) -> InboxNotificationRow:
    """Stage an entry without committing the caller's work."""
    row = InboxNotificationRow(
        notification_id=f"inbox_{uuid.uuid4().hex}",
        user_email=user_email,
        kind=kind,
        title=title[:200],
        body=body[:2000],
        href=_relative_href(href),
        created_at=datetime.now(UTC),
    )
    session.add(row)
    return row


def notice_fix_available(row: InboxNotificationRow) -> bool:
    """Whether the person can ask their assistant to fix this entry now."""
    return (
        row.kind in SYSTEM_NOTICE_KINDS
        and row.kind not in _INFORMATIONAL_KINDS
        and row.resolved_at is None
    )


async def recipient_is_admin(session: AsyncSession, user_email: str) -> bool:
    """Whether ``user_email`` may currently see ``admins`` notices."""
    return bool(
        await session.scalar(
            select(true()).where(
                User.email == user_email, User.role == "admin", User.is_active.is_(True)
            )
        )
    )


def visible_now() -> Any:
    """Filter for the entries their recipient may see, judged inside the same statement.

    The recipient's role is read by the statement that uses it (a correlated subquery on
    their user row), so a role change committed before it runs always counts.
    """
    return or_(
        InboxNotificationRow.audience.is_(None),
        exists().where(
            User.email == InboxNotificationRow.user_email,
            User.role == "admin",
            User.is_active.is_(True),
        ),
    )


async def notice_visible(session: AsyncSession, row: InboxNotificationRow) -> bool:
    """Whether the recipient may see ``row`` with the role they have now."""
    return row.audience is None or await recipient_is_admin(session, row.user_email)


def _insert(session: AsyncSession) -> Any:
    if session.get_bind().dialect.name == "postgresql":
        return postgresql_insert(InboxNotificationRow)
    return sqlite_insert(InboxNotificationRow)


async def stage_system_notice(
    session: AsyncSession, notice: SystemNotice
) -> InboxNotificationRow | None:
    """Open or reopen ``notice`` in the caller's transaction.

    Returns the row when it is new or reopened, which the caller publishes with
    :func:`publish_notification` after commit (one push per occurrence). Repeating
    an open notice only refreshes its facts and returns ``None``.

    Every step is one atomic statement in the caller's transaction, so a rollback
    takes the notice with it: an insert that does nothing when the notice exists,
    then a reopen conditional on it being resolved, else a refresh conditional on
    it being open. Of two concurrent reopens one wins; the other sees it open.
    """
    now = datetime.now(UTC)
    facts = {
        "kind": notice.kind,
        "severity": notice.severity,
        "title": notice.title,
        "body": notice.body,
        "href": notice.href,
        "subject": notice.subject.model_dump(exclude_none=True),
        "audience": notice.audience,
    }
    same = (
        InboxNotificationRow.user_email == notice.user_email,
        InboxNotificationRow.dedupe_key == notice.dedupe_key,
    )
    notification_id = await session.scalar(
        _insert(session)
        .values(
            notification_id=f"inbox_{uuid.uuid4().hex}",
            user_email=notice.user_email,
            dedupe_key=notice.dedupe_key,
            created_at=now,
            occurrence=1,
            **facts,
        )
        .on_conflict_do_nothing(index_elements=["user_email", "dedupe_key"])
        .returning(InboxNotificationRow.notification_id)
    )
    if notification_id is None:
        # A resolve can land between the two updates; then try the reopen again.
        for _ in range(3):
            notification_id = await session.scalar(
                update(InboxNotificationRow)
                .where(*same, InboxNotificationRow.resolved_at.is_not(None))
                .values(
                    **facts,
                    resolved_at=None,
                    read_at=None,
                    created_at=now,
                    occurrence=InboxNotificationRow.occurrence + 1,
                )
                .returning(InboxNotificationRow.notification_id)
                .execution_options(synchronize_session=False)
            )
            if notification_id is not None:
                break
            refreshed = await session.scalar(
                update(InboxNotificationRow)
                .where(*same, InboxNotificationRow.resolved_at.is_(None))
                .values(**facts)
                .returning(InboxNotificationRow.notification_id)
                .execution_options(synchronize_session=False)
            )
            if refreshed is not None:
                return None
        else:
            raise RuntimeError("system notice changed state on every attempt")
    return await session.get(InboxNotificationRow, notification_id, populate_existing=True)


async def resolve_system_notice(session: AsyncSession, *, user_email: str, dedupe_key: str) -> bool:
    """Mark the open notice for ``dedupe_key`` resolved; False when none is open.

    The caller commits and then calls :meth:`InboxService.notify_changed`.
    """
    resolved = await session.scalar(
        update(InboxNotificationRow)
        .where(
            InboxNotificationRow.user_email == user_email,
            InboxNotificationRow.dedupe_key == dedupe_key,
            InboxNotificationRow.resolved_at.is_(None),
        )
        .values(resolved_at=datetime.now(UTC))
        .returning(InboxNotificationRow.notification_id)
        .execution_options(synchronize_session=False)
    )
    return resolved is not None


async def admin_recipients(session: AsyncSession) -> list[str]:
    """People who receive instance-wide notices (a retired model, a provider sign-in)."""
    return list(
        (
            await session.scalars(
                select(User.email)
                .where(User.role == "admin", User.is_active.is_(True))
                .order_by(User.email)
            )
        ).all()
    )


def stage_share_notification(
    session: AsyncSession,
    *,
    recipient: str | None,
    actor: str,
    resource_type: Literal["agent", "project", "knowledgebase"],
    resource_id: str,
    resource_name: str,
    change: Literal["shared", "updated", "revoked"],
) -> InboxNotificationRow | None:
    """Describe an effective access transition, excluding self notifications."""
    if not recipient or recipient == actor:
        return None
    label = {"agent": "agent", "project": "project", "knowledgebase": "knowledge base"}[
        resource_type
    ]
    title = {
        "shared": f"{label.capitalize()} shared with you",
        "updated": f"{label.capitalize()} access updated",
        "revoked": f"{label.capitalize()} access removed",
    }[change]
    action = {
        "shared": "shared",
        "updated": "updated your access to",
        "revoked": "removed your access to",
    }[change]
    prefix = {"agent": "agents", "project": "projects", "knowledgebase": "knowledge"}[resource_type]
    return stage_notification(
        session,
        user_email=recipient,
        kind=f"sharing.{resource_type}.{change}",
        title=title,
        body=f"{actor} {action} {label} “{resource_name}”.",
        href="/notifications"
        if change == "revoked"
        else f"/{prefix}/{quote(resource_id, safe='')}",
    )


async def publish_notification(
    event_bus: EventBus | None, row: InboxNotificationRow | None
) -> None:
    """Emit the committed pointer; the inbox owner handles realtime delivery."""
    if event_bus is not None and row is not None:
        await event_bus.publish(
            Event(
                type=EventType.INBOX_CREATED,
                data={"user_email": row.user_email, "notification_id": row.notification_id},
            )
        )


class InboxService:
    """Recipient-scoped inbox reads, acknowledgement, and delivery hints."""

    def __init__(
        self, session_factory: async_sessionmaker[AsyncSession], event_bus: EventBus
    ) -> None:
        self._session_factory = session_factory
        self._event_bus = event_bus
        self.cluster_signals: Any = None
        event_bus.subscribe(EventType.INBOX_CREATED, self._handle_created)

    async def publish(self, row: InboxNotificationRow | None) -> None:
        """Publish after the producer has committed and released its session."""
        await publish_notification(self._event_bus, row)

    async def notify_changed(self, user_email: str) -> None:
        """Refresh open inbox views after a committed change that is not new (a resolution)."""
        await self._publish_change(user_email)

    async def _handle_created(self, event: Event) -> None:
        async with self._session_factory() as session:
            row = await session.get(InboxNotificationRow, event.data.get("notification_id"))
            if row is None or row.user_email != event.data.get("user_email"):
                return
            if not await notice_visible(session, row):
                return
            user_email = row.user_email
        await self._publish_change(user_email)

    async def _publish_change(self, user_email: str) -> None:
        await self._event_bus.publish(
            Event(type=EventType.INBOX_CHANGED, data={"user_email": user_email})
        )
        if self.cluster_signals is not None:
            from cognis.core.cluster_signals import ClusterSignalKind, ClusterSignalScope

            await self.cluster_signals.publish(
                ClusterSignalKind.INBOX_CHANGED,
                scope=ClusterSignalScope(owner_token=self.cluster_signals.owner_token(user_email)),
                revision=uuid.uuid4().hex,
            )

    async def list_page(
        self, user_email: str, *, cursor: str | None = None, unread: bool = False, limit: int = 30
    ) -> InboxPage:
        """Read newest-first; cursors never cross recipient boundaries."""
        async with self._session_factory() as session:
            visible = visible_now()
            predicates = [InboxNotificationRow.user_email == user_email, visible]
            if unread:
                predicates.append(InboxNotificationRow.read_at.is_(None))
            if cursor:
                anchor = await session.scalar(
                    select(InboxNotificationRow).where(
                        InboxNotificationRow.user_email == user_email,
                        InboxNotificationRow.notification_id == cursor,
                        visible,
                    )
                )
                if anchor is None:
                    raise ValueError("Invalid inbox cursor")
                predicates.append(
                    or_(
                        InboxNotificationRow.created_at < anchor.created_at,
                        and_(
                            InboxNotificationRow.created_at == anchor.created_at,
                            InboxNotificationRow.notification_id < anchor.notification_id,
                        ),
                    )
                )
            rows = list(
                (
                    await session.scalars(
                        select(InboxNotificationRow)
                        .where(*predicates)
                        .order_by(
                            InboxNotificationRow.created_at.desc(),
                            InboxNotificationRow.notification_id.desc(),
                        )
                        .limit(limit + 1)
                    )
                ).all()
            )
            unread_count = await session.scalar(
                select(func.count())
                .select_from(InboxNotificationRow)
                .where(
                    InboxNotificationRow.user_email == user_email,
                    InboxNotificationRow.read_at.is_(None),
                    visible,
                )
            )
            return InboxPage(
                items=[InboxItem.from_row(row) for row in rows[:limit]],
                unread_count=unread_count or 0,
                next_cursor=rows[limit - 1].notification_id if len(rows) > limit else None,
            )

    async def mark_read(self, user_email: str, ids: list[str]) -> None:
        """Acknowledge explicit visible IDs, preserving concurrently arriving items."""
        async with self._session_factory() as session:
            await session.execute(
                update(InboxNotificationRow)
                .where(
                    InboxNotificationRow.user_email == user_email,
                    InboxNotificationRow.notification_id.in_(ids),
                    InboxNotificationRow.read_at.is_(None),
                    visible_now(),
                )
                .values(read_at=datetime.now(UTC))
            )
            await session.commit()
        await self._publish_change(user_email)
