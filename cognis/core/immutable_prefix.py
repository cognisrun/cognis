"""Helpers for immutable prefix reconstruction and audit snapshots."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from cognis.models.session import SessionEvent

# The skill catalog in the system prompt. It has no message event: the snapshot
# itself carries it, so a controller that does not know it yet ignores it.
SKILL_CATALOG = "available_skills"

PREFIX_SOURCE_ORDER = {
    "identity": 0,
    "project_instructions": 1,
    "memory_instructions": 2,
    "core_memories": 3,
    "managed_channel_policy": 4,
    SKILL_CATALOG: 5,
    "compaction_summary": 6,
}

PREFIX_EVENT_TYPES = frozenset({"system_message", "developer_message", "context_snapshot"})


@dataclass(slots=True)
class ImmutablePrefixEntry:
    """A stable immutable-prefix constituent persisted in Intaris."""

    role: str
    source: str
    content: str
    seq: int = 0


def sort_prefix_entries(entries: list[ImmutablePrefixEntry]) -> list[ImmutablePrefixEntry]:
    """Return prefix entries in the canonical Cognis order."""

    return sorted(
        entries,
        key=lambda entry: (PREFIX_SOURCE_ORDER.get(entry.source, 100), entry.seq),
    )


def build_prefix_message_events(entries: list[ImmutablePrefixEntry]) -> list[SessionEvent]:
    """Build the typed Intaris message events for immutable-prefix constituents."""

    session_events: list[SessionEvent] = []
    for entry in sort_prefix_entries(entries):
        if entry.source == SKILL_CATALOG:
            continue
        event_type = "system_message" if entry.role == "system" else "developer_message"
        data: dict[str, object] = {
            "role": entry.role,
            "content": entry.content,
            "content_type": "text",
            "source": entry.source,
        }
        if entry.source == "managed_channel_policy":
            data.update(
                {
                    "context_injection": True,
                    "replayable": True,
                    "replay_scope": "conversation",
                    "visibility": "agent_context",
                    "model_role": "developer",
                    "trust": "trusted",
                    "context_key": "managed_channel_policy",
                }
            )
        session_events.append(
            SessionEvent(
                type=event_type,
                data=data,
            )
        )
    return session_events


def build_context_snapshot_event(
    entries: list[ImmutablePrefixEntry],
    *,
    snapshot_source: str,
    extras: dict[str, object] | None = None,
) -> SessionEvent:
    """Build a context_snapshot event referencing already-persisted entries."""

    ordered = sort_prefix_entries(entries)
    return SessionEvent(
        type="context_snapshot",
        data={
            "source": snapshot_source,
            "entries": [
                {
                    "role": entry.role,
                    "source": entry.source,
                    "seq": entry.seq,
                }
                for entry in ordered
                if entry.source != SKILL_CATALOG
            ],
            "extras": extras or {},
            "captured_at": datetime.now(UTC).isoformat(),
            **{entry.source: entry.content for entry in ordered if entry.source == SKILL_CATALOG},
        },
    )


def snapshot_skill_catalog(snapshot_data: dict[str, Any]) -> list[ImmutablePrefixEntry]:
    """Return the skill catalog a context_snapshot event carries, if it has one."""

    content = snapshot_data.get(SKILL_CATALOG)
    if not isinstance(content, str):
        return []
    return [ImmutablePrefixEntry(role="developer", source=SKILL_CATALOG, content=content)]


def build_context_snapshot_events(
    entries: list[ImmutablePrefixEntry],
    *,
    snapshot_source: str,
    extras: dict[str, object] | None = None,
) -> list[SessionEvent]:
    """Build constituent audit events plus a trailing context_snapshot event."""

    session_events = build_prefix_message_events(entries)
    session_events.append(
        SessionEvent(
            type="context_snapshot",
            data=build_context_snapshot_event(
                entries,
                snapshot_source=snapshot_source,
                extras=extras,
            ).data,
        )
    )
    return session_events
