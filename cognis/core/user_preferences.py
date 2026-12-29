"""Dock pins and dismissed notices in a person's stored preferences, and the announcement of changes.

People pin agents, apps, projects and conversations in the dashboard dock; agents manage the same list
through the ``dashboard_dock`` tool. People and agents also dismiss or snooze dashboard
notices (``dashboard_notices``). Both change ``display.dock_pins`` and
``display.dismissed_notices`` only through the operations here, never by writing a
whole preferences snapshot: each operation reads and writes the stored row under a row
lock, and an ordinary preferences save keeps the stored pins and dismissals. Every committed preference
change is announced so the person's open pages re-read them: on this replica
through the event bus, on the others through a cluster signal.
"""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, get_args

import sqlalchemy as sa
from pydantic import TypeAdapter, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from cognis.api.models import (
    MAX_DISMISSED_NOTICES,
    MAX_DOCK_PINS,
    PAGE_NOTICE_KINDS,
    ROW_NOTICE_KINDS,
    DashboardIssueKind,
    DismissedNotice,
    DockPin,
    NoticeKey,
    UserPreferencesResponse,
)
from cognis.api.user_preferences import (
    USER_PREFERENCES_STATE_KEY,
    preferences_from_state,
    stored_preferences,
)
from cognis.core.events import Event, EventBus, EventType
from cognis.core.packages.access import readable_configurations
from cognis.core.project_access import can_read_conversation
from cognis.store.models import Agent, Conversation, PackageVersionRow, User
from cognis.store.queries import (
    get_user_ui_state_value,
    list_projects_for_user,
    upsert_user_ui_state,
    visible_agent_ids,
)

_PIN = TypeAdapter(DockPin)
_NOTICE_KEY = TypeAdapter(NoticeKey)
MAX_SNOOZE = timedelta(days=366)
# What a key may start with: an issue kind this server produces, a notice only the page computes, or a row.
NOTICE_KINDS = frozenset(get_args(DashboardIssueKind)) | PAGE_NOTICE_KINDS | ROW_NOTICE_KINDS


class DockPinError(ValueError):
    """A pin the dock cannot keep: malformed, not something the person can use, or the list is full."""


class NoticeError(ValueError):
    """A dismissal the dashboard cannot keep: an unknown kind, or a snooze that is not a future time."""


class DockPinForbiddenError(PermissionError):
    """The account may not change its preferences: inactive, or a read-only viewer."""


def validate_pin(value: str) -> str:
    """Return the pin, or raise :class:`DockPinError` naming the expected form."""
    try:
        return _PIN.validate_python(value)
    except ValidationError as exc:
        raise DockPinError(
            f"Invalid dock item {value!r}: use agent:<agent_id>, app:<app_id>, project:<project_id> "
            "or conversation:<conversation_id>"
        ) from exc


class UserPreferencesService:
    """Reads and changes dock pins and announces preference changes to the person's pages."""

    def __init__(
        self, session_factory: Callable[[], AsyncSession], event_bus: EventBus | None
    ) -> None:
        self._session_factory = session_factory
        self._event_bus = event_bus
        self.cluster_signals: Any = None

    async def dock_pins(self, user_email: str) -> list[str]:
        """The person's pins in their order."""
        async with self._session_factory() as session:
            value = await get_user_ui_state_value(session, user_email, USER_PREFERENCES_STATE_KEY)
        return list(preferences_from_state(value).display.dock_pins)

    async def pin(
        self, user_email: str, item: str, position: int | None = None
    ) -> UserPreferencesResponse:
        """Keep ``item`` in the dock at ``position`` (zero-based), else last; moves a kept item."""
        pin = validate_pin(item)

        def add(pins: list[str]) -> list[str]:
            rest = [entry for entry in pins if entry != pin]
            at = len(rest) if position is None else max(0, min(position, len(rest)))
            return [*rest[:at], pin, *rest[at:]]

        return await self._change(user_email, add)

    async def unpin(self, user_email: str, item: str) -> UserPreferencesResponse:
        """Stop keeping ``item`` in the dock."""
        pin = validate_pin(item)
        return await self._change(
            user_email, lambda pins: [entry for entry in pins if entry != pin]
        )

    async def set_pins(self, user_email: str, items: list[str]) -> UserPreferencesResponse:
        """Replace the whole ordered list of kept items."""
        wanted = [validate_pin(item) for item in items]
        return await self._change(user_email, lambda _: wanted)

    async def keymap(self, user_email: str) -> str:
        """The keys the person's apps answer to: ``standard`` or ``vim``."""
        async with self._session_factory() as session:
            value = await get_user_ui_state_value(session, user_email, USER_PREFERENCES_STATE_KEY)
        return preferences_from_state(value).display.keymap

    async def set_keymap(
        self, user_email: str, keymap: Literal["standard", "vim"]
    ) -> UserPreferencesResponse:
        """Make every app answer to the ``keymap`` keys on all the person's devices."""

        async def apply(_: AsyncSession, preferences: UserPreferencesResponse) -> bool:
            if preferences.display.keymap == keymap:
                return False
            preferences.display.keymap = keymap
            return True

        return await self._edit(user_email, apply)

    async def dismissed_notices(self, user_email: str) -> dict[str, DismissedNotice]:
        """The person's dismissed and snoozed dashboard notices by key."""
        async with self._session_factory() as session:
            value = await get_user_ui_state_value(session, user_email, USER_PREFERENCES_STATE_KEY)
        return dict(preferences_from_state(value).display.dismissed_notices)

    async def dismiss_notice(
        self,
        user_email: str,
        key: str,
        level: Literal["critical", "warning", "info"],
        until: datetime | None = None,
    ) -> UserPreferencesResponse:
        """Hide a notice until it gets worse than ``level`` (or, for a snooze, until ``until``)."""
        now = datetime.now(UTC)
        entry = DismissedNotice(level=level, until=until, at=now)
        valid_key = _NOTICE_KEY.validate_python(key)
        kind = valid_key.partition(":")[0]
        if kind not in NOTICE_KINDS:
            raise NoticeError(f"{kind!r} is not a notice kind")
        if kind == "attention" and entry.until is None:
            # A question or approval that waits for the person blocks work: it can be put off, never hidden.
            raise NoticeError("A request that waits for you can only be put off: pass until.")
        if entry.until is not None and not now < entry.until <= now + MAX_SNOOZE:
            raise NoticeError("until must be in the future, within a year")

        async def hide(_: AsyncSession, preferences: UserPreferencesResponse) -> bool:
            notices = preferences.display.dismissed_notices
            # Every dismissal is a new entry (its time), so cleanup of the one it replaces cannot remove it.
            notices.pop(valid_key, None)
            notices[valid_key] = entry
            # Snoozes that ended go first, then the oldest, when more is kept than the page holds.
            for key in [k for k, v in notices.items() if v.until is not None and v.until <= now]:
                del notices[key]
            while len(notices) > MAX_DISMISSED_NOTICES:
                del notices[next(iter(notices))]
            return True

        return await self._edit(user_email, hide)

    async def restore_notices(self, user_email: str, keys: list[str]) -> UserPreferencesResponse:
        """Forget dismissals, so the notices show again if they are still current."""

        async def show(_: AsyncSession, preferences: UserPreferencesResponse) -> bool:
            notices = preferences.display.dismissed_notices
            found = [key for key in keys if key in notices]
            for key in found:
                del notices[key]
            return bool(found)

        return await self._edit(user_email, show)

    async def forget_notices(
        self, user_email: str, stale: Mapping[str, DismissedNotice]
    ) -> UserPreferencesResponse:
        """Drop dismissals that are unchanged since they were read as stale; newer ones stay."""

        async def forget(_: AsyncSession, preferences: UserPreferencesResponse) -> bool:
            notices = preferences.display.dismissed_notices
            found = [key for key, entry in stale.items() if notices.get(key) == entry]
            for key in found:
                del notices[key]
            return bool(found)

        return await self._edit(user_email, forget)

    async def _change(
        self, user_email: str, change: Callable[[list[str]], list[str]]
    ) -> UserPreferencesResponse:
        async def apply(session: AsyncSession, preferences: UserPreferencesResponse) -> bool:
            pins = list(dict.fromkeys(change(list(preferences.display.dock_pins))))
            if len(pins) > MAX_DOCK_PINS:
                raise DockPinError(f"The dock keeps at most {MAX_DOCK_PINS} items")
            if pins == preferences.display.dock_pins:
                return False
            # Only new pins must name something the person can use; a kept pin
            # whose agent or app went away can still be moved or removed.
            await _require_usable(
                session,
                user_email,
                [pin for pin in pins if pin not in preferences.display.dock_pins],
            )
            preferences.display.dock_pins = pins
            return True

        return await self._edit(user_email, apply)

    async def _edit(
        self,
        user_email: str,
        edit: Callable[[AsyncSession, UserPreferencesResponse], Awaitable[bool]],
    ) -> UserPreferencesResponse:
        """Apply ``edit`` to the stored preferences under the row lock; it returns whether it changed them."""
        # The row lock orders this read-modify-write against the other operations
        # here and against ordinary preference saves, which also lock it.
        async with self._session_factory() as session:
            # Checked on every change, not at admission: an agent may act long
            # after its person was deactivated or made a viewer.
            user = await session.get(User, user_email)
            if user is None or not user.is_active or user.role == "viewer":
                raise DockPinForbiddenError("This account cannot change its dock")
            value = await get_user_ui_state_value(
                session, user_email, USER_PREFERENCES_STATE_KEY, for_update=True
            )
            preferences = preferences_from_state(value)
            if not await edit(session, preferences):
                return preferences
            await upsert_user_ui_state(
                session, user_email, USER_PREFERENCES_STATE_KEY, stored_preferences(preferences)
            )
            await session.commit()
        await self.publish_change(user_email)
        return preferences

    async def publish_change(self, user_email: str) -> None:
        """Tell the person's open pages to re-read their preferences; call after commit."""
        if self._event_bus is not None:
            await self._event_bus.publish(
                Event(type=EventType.PREFERENCES_CHANGED, data={"user_email": user_email})
            )
        if self.cluster_signals is not None:
            from cognis.core.cluster_signals import ClusterSignalKind, ClusterSignalScope

            await self.cluster_signals.publish(
                ClusterSignalKind.PREFERENCES_CHANGED,
                scope=ClusterSignalScope(owner_token=self.cluster_signals.owner_token(user_email)),
                revision=uuid.uuid4().hex,
            )


async def _require_usable(session: AsyncSession, user_email: str, pins: list[str]) -> None:
    """Raise unless every pin names an agent, app, project or conversation the person can use now.

    The error does not say whether an item is missing or belongs to someone else.
    """
    found = await usable_dock_items(session, user_email, pins)
    for pin in pins:
        if pin not in found:
            raise DockPinError(f"{pin} is not one of your agents, apps, projects or conversations")


async def usable_dock_items(session: AsyncSession, user_email: str, pins: list[str]) -> set[str]:
    """The ``agent:``, ``app:``, ``project:`` and ``conversation:`` items the person can use now.

    Uses the visibility that lists the dashboard's agents, apps and projects, and the
    read check of the conversation API. Items of any other form are never usable.
    """
    agents = [pin.removeprefix("agent:") for pin in pins if pin.startswith("agent:")]
    apps = [pin.removeprefix("app:") for pin in pins if pin.startswith("app:")]
    projects = [pin.removeprefix("project:") for pin in pins if pin.startswith("project:")]
    conversations = [
        pin.removeprefix("conversation:") for pin in pins if pin.startswith("conversation:")
    ]
    found: set[str] = set()
    if conversations:
        rows = await session.scalars(
            sa.select(Conversation).where(Conversation.conversation_id.in_(conversations))
        )
        for row in rows:
            if await can_read_conversation(session, row, user_email):
                found.add(f"conversation:{row.conversation_id}")
    if projects:
        # The projects the dashboard lists: active ones the person owns or was granted.
        found.update(
            f"project:{row.project_id}"
            for row in await list_projects_for_user(session, user_email)
            if row.project_id in projects
        )
    if agents:
        # The agents the dock offers: the person's primary agents a person talks to.
        visible = visible_agent_ids(user_email).subquery()
        rows = await session.scalars(
            sa.select(Agent.agent_id)
            .join(visible, visible.c.agent_id == Agent.agent_id)
            .where(
                Agent.agent_id.in_(agents),
                Agent.agent_type == "primary",
                Agent.hidden.is_(False),
                Agent.is_system.is_(False),
            )
        )
        found.update(f"agent:{agent_id}" for agent_id in rows)
    if apps:
        # A setup is an app only when the release it is pinned to declares one.
        configured = readable_configurations(user_email).subquery()
        releases = await session.execute(
            sa.select(configured.c.configuration_id, PackageVersionRow.manifest)
            .join(
                PackageVersionRow,
                sa.and_(
                    PackageVersionRow.package_id == configured.c.package_id,
                    PackageVersionRow.version == configured.c.package_version,
                ),
            )
            .where(configured.c.configuration_id.in_(apps), configured.c.status != "removed")
        )
        found.update(
            f"app:{configuration_id}"
            for configuration_id, manifest in releases
            if (manifest or {}).get("app")
        )
    return found
