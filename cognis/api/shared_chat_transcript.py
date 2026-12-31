"""The messages of a chat for members on other instances, from canonical events.

Only what was said and shown: no thinking, no tool calls or results, no notices, no context.
Everything else that the timeline may get later stays here, because messages are picked by kind.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import async_sessionmaker

from cognis.api.chat_v2.normalizer import normalize_session_events
from cognis.api.chat_v2.projector import project_timeline
from cognis.api.chat_v2.schemas import (
    ArtifactTimelineItem,
    AssistantDeliverableTimelineItem,
    MessageTimelineItem,
    TimelineItem,
)
from cognis.core.federation.project_api import MAX_MESSAGE_PAGE_BYTES, PAGE_SIZE
from cognis.core.federation.project_reads import (
    InvalidCursorError,
    TranscriptMessage,
    TranscriptPage,
)
from cognis.providers.guardrails.events import EventStoreAuthority
from cognis.store.models import Agent, Conversation
from cognis.store.queries import list_conversation_sessions

_EVENTS_PER_READ = 500
# A long run of an agent can have many events between two messages. After this many reads the
# page is given out as it is, perhaps empty, with the place where it stopped.
_MAX_READS = 6
_PLACE = re.compile(r"([0-9]{1,9})\.([0-9]{1,18})")
_CUT = "\n\n[…]"


class SharedChatTranscript:
    """Reads a page of messages across the sessions of a chat (a ``ReadTranscript``).

    A place is ``<session>.<event>``, counted from the oldest session, so it names no session
    and stays valid when the chat gets a new one.
    """

    def __init__(self, factory: async_sessionmaker[Any], event_store: Any) -> None:
        """``event_store`` is asked with the authority of the chat's author."""
        self._factory = factory
        self._event_store = event_store

    async def __call__(
        self, conversation: Conversation, agent: Agent, before: str | None
    ) -> TranscriptPage:
        """Return the newest messages, or the ones before a place."""
        async with self._factory() as session:
            rows = await list_conversation_sessions(
                session, conversation.conversation_id, root_only=True, order="asc"
            )
            sessions = [row.session_id for row in rows]
        index, seq = _start(before, len(sessions))
        reader = self._event_store.bind(
            EventStoreAuthority(
                user_email=conversation.user_email,
                agent_id=conversation.agent_id,
                agent_owner_email=agent.owner_email,
            )
        )
        found: list[TranscriptMessage] = []  # The newest first.
        size = 0
        for _ in range(_MAX_READS):
            if index < 0:
                return TranscriptPage(found[::-1], None)
            page = await reader.read_session_events(
                session_id=sessions[index],
                before_seq=seq,
                limit=_EVENTS_PER_READ,
                direction="backward",
            )
            events = sorted(page.events, key=lambda event: event.seq)
            # Compaction copies the last events of a session into the next one.
            told = [event for event in events if event.data.get("compaction_tail") is not True]
            timeline = project_timeline(normalize_session_events(told).events).timeline
            for message in reversed(_messages(index, timeline.items)):
                content = message.content.encode()
                if found and (
                    len(found) >= PAGE_SIZE or size + len(content) > MAX_MESSAGE_PAGE_BYTES
                ):
                    # Everything before the last one that fits.
                    return TranscriptPage(found[::-1], found[-1].message_id)
                size += len(content)
                found.append(message)
            if len(events) < _EVENTS_PER_READ or events[0].seq <= 1:
                index, seq = index - 1, None
            else:
                seq = events[0].seq
        return TranscriptPage(
            found[::-1], None if index < 0 else f"{index}.{0 if seq is None else seq}"
        )


def _start(before: str | None, count: int) -> tuple[int, int | None]:
    if before is None:
        return count - 1, None
    place = _PLACE.fullmatch(before)
    if place is None:
        raise InvalidCursorError
    index, seq = int(place[1]), int(place[2])
    # No event has the number 0, so there it means the end of the session.
    return min(index, count - 1), seq or None


def _messages(index: int, items: list[TimelineItem]) -> list[TranscriptMessage]:
    messages: list[TranscriptMessage] = []
    for item in items:
        seq = min((ref.seq for ref in item.source_refs), default=0)
        if not seq:
            continue
        files: list[tuple[str, str]] = []
        content = ""
        role = "assistant"
        if isinstance(item, MessageTimelineItem):
            if item.role == "system" or item.notice_kind:
                continue
            role, content = item.role, item.content
            files = [
                (attachment.artifact_id, attachment.filename)
                for attachment in item.attachments
                if attachment.artifact_id
            ]
            if not content.strip() and not files:
                continue
        elif isinstance(item, AssistantDeliverableTimelineItem):
            files = [(item.deliverable_id, item.title or "Document")]
        elif isinstance(item, ArtifactTimelineItem):
            files = [(item.artifact_id, item.title or item.filename)]
        else:
            continue
        messages.append(
            TranscriptMessage(
                message_id=f"{index}.{seq}",
                role="user" if role == "user" else "assistant",
                content=_shortened(content),
                created_at=_time(item.created_at),
                files=files,
            )
        )
    # In the order of the events, which is what a place counts.
    return sorted(messages, key=lambda message: int(message.message_id.partition(".")[2]))


def _shortened(content: str) -> str:
    data = content.encode()
    if len(data) <= MAX_MESSAGE_PAGE_BYTES:
        return content
    return data[:MAX_MESSAGE_PAGE_BYTES].decode(errors="ignore") + _CUT


def _time(value: str | None) -> datetime | None:
    if value is None:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None
