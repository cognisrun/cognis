"""Tells a person's chat list and open chats that one of their contact chats changed."""

from __future__ import annotations

import uuid
from typing import TYPE_CHECKING

from cognis.core.events import Event, EventBus, EventType

if TYPE_CHECKING:
    from cognis.core.cluster_signals import ClusterSignalService


class ContactChanges:
    """The one sender of these signals. They hold no content; clients read the chat again."""

    def __init__(self, event_bus: EventBus) -> None:
        """``cluster_signals`` is set once it exists; until then only this controller hears."""
        self._event_bus = event_bus
        self.cluster_signals: ClusterSignalService | None = None

    async def publish(self, conversation_id: str, recipient_email: str) -> None:
        """Signal a committed change on every controller."""
        await self._event_bus.publish(
            Event(
                type=EventType.CONVERSATION_UPDATED,
                data={"conversation_id": conversation_id, "user_email": recipient_email},
            )
        )
        if self.cluster_signals is not None:
            from cognis.core.cluster_signals import ClusterSignalKind, ClusterSignalScope

            await self.cluster_signals.publish(
                ClusterSignalKind.SIDEBAR_CHANGED,
                scope=ClusterSignalScope(
                    conversation_id=conversation_id,
                    owner_token=self.cluster_signals.owner_token(recipient_email),
                ),
                revision=uuid.uuid4().hex,
            )
