"""Copy an agent's memories between the Mnemory and notes backends.

A person switching an agent's memory backend keeps what the agent knew: the
memories of the previous backend are copied into the current one. Copies carry
their origin (``origin_ref`` on notes, the ``origin`` label in Mnemory), so
running the same copy again adds only what is new: the notes store inserts a
note only when its origin is absent, checked inside the write against the store
revision it commits on. Callers serialize imports per agent and person
(``import_lease_key``) and, because every agent of a person shares the profile,
per person (``person_import_lease_key``). Each run writes under its own call IDs
(``run_id``), so a later run is never taken for a replay of an earlier one. An
import never deletes. Memory content
passes through the controller and is never logged or stored in Cognis tables.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from cognis.providers.memory.notes import sql as notes_sql
from cognis.providers.memory.notes.provider import MAX_BATCH, NoteInput, NotesMemoryProvider
from cognis.providers.memory.notes.store import NotesStoreError

logger = logging.getLogger(__name__)

# Mnemory memory_type -> note kind, and back.
MNEMORY_TO_NOTE_KIND = {
    "preference": "preference",
    "fact": "fact",
    "episodic": "fact",
    "procedural": "procedure",
    "context": "project",
}
NOTE_TO_MNEMORY_TYPE = {
    "preference": "preference",
    "fact": "fact",
    "decision": "fact",
    "procedure": "procedural",
    "project": "context",
}
MNEMORY_PAGE_LIMIT = 200
ORIGIN_LABEL = "origin"


def import_lease_key(agent_id: str, user_email: str) -> str:
    """The coordination lease that serializes imports into one agent's memory of a person."""
    return f"memory_import:{agent_id}:{user_email}"


def person_import_lease_key(user_email: str) -> str:
    """The lease that serializes imports that write the person's shared memory."""
    return f"memory_import_person:{user_email}"


async def _all_mnemory_memories(mnemory: Any, *, agent_id: str, user_email: str) -> list[Any]:
    """Every active memory of the scope, following Mnemory's cursor."""
    found: list[Any] = []
    cursor: str | None = None
    while True:
        page, cursor = await mnemory.browse_memories(
            cursor=cursor, limit=MNEMORY_PAGE_LIMIT, agent_id=agent_id, user_email=user_email
        )
        found.extend(page)
        if cursor is None:
            return found


@dataclass(slots=True)
class CopyResult:
    """What a copy did; counts only, never content."""

    copied: int = 0
    already_copied: int = 0
    # Memories left out: over a notes budget, or the agent's own notes, which
    # Mnemory does not store as written.
    skipped: dict[str, int] = field(default_factory=dict)

    def skip(self, reason: str, count: int = 1) -> None:
        """Count ``count`` memories left out for ``reason``."""
        self.skipped[reason] = self.skipped.get(reason, 0) + count

    def as_dict(self) -> dict[str, Any]:
        """The result as the API returns it."""
        return {
            "copied": self.copied,
            "already_copied": self.already_copied,
            "skipped": dict(self.skipped),
        }


async def copy_mnemory_to_notes(
    mnemory: Any, notes: NotesMemoryProvider, *, agent_id: str, user_email: str, run_id: str
) -> CopyResult:
    """Copy the agent's Mnemory memories about this person into its notes.

    Memories about the person go to the profile, the agent's own to its store.
    Imported memories are not quotes of the person, so they count as inferred.
    A batch that would exceed a notes budget is refused whole and counted as
    ``over_budget``; the copy continues with the other store.
    """
    result = CopyResult()
    memories = await _all_mnemory_memories(mnemory, agent_id=agent_id, user_email=user_email)
    done = await _origin_refs(notes, agent_id, user_email)
    pending: dict[bool, list[NoteInput]] = {True: [], False: []}
    for memory in memories:
        origin = f"mnemory:{memory['id']}"
        if origin in done:
            result.already_copied += 1
            continue
        metadata = memory.get("metadata") or {}
        body = str(memory.get("memory") or "").strip()
        if not body:
            result.skip("empty")
            continue
        about_person = metadata.get("role", "user") != "assistant"
        pending[about_person].append(
            NoteInput(
                kind=MNEMORY_TO_NOTE_KIND.get(str(metadata.get("memory_type")), "fact"),
                body=body,
                about_person=about_person,
                source="user" if about_person else "agent",
                stated=False,
                origin_ref=origin,
            )
        )
    for about_person, inputs in pending.items():
        for start in range(0, len(inputs), MAX_BATCH):
            batch = inputs[start : start + MAX_BATCH]
            store = "profile" if about_person else "agent"
            call_id = f"import:{run_id}:{store}:{start // MAX_BATCH}"
            try:
                await notes.add(agent_id, user_email, batch, call_id=call_id)
            except NotesStoreError as exc:
                if exc.code != "memory_budget_exceeded":
                    raise
                result.skip("over_budget", len(inputs) - start)
                break
            result.copied += len(batch)
    logger.info(
        "memories copied to notes",
        extra={"extra_data": {"agent_id": agent_id, **result.as_dict()}},
    )
    return result


async def copy_notes_to_mnemory(
    notes: NotesMemoryProvider,
    mnemory: Any,
    *,
    agent_id: str,
    user_email: str,
) -> CopyResult:
    """Copy the agent's live notes about the person into Mnemory.

    Notes are stored as written (no extraction), labelled with their origin;
    one whose origin Mnemory already has is skipped. The agent's own notes are
    counted as ``agent_notes``: Mnemory does not store assistant memories as
    written, and extraction would change them.
    """
    result = CopyResult()
    existing = await _all_mnemory_memories(mnemory, agent_id=agent_id, user_email=user_email)
    done = {
        str(((item.get("metadata") or {}).get("labels") or {}).get(ORIGIN_LABEL))
        for item in existing
    }
    agent_key, profile_key = notes.keys(agent_id, user_email)
    agent_notes = await notes.stores.read_pages(agent_key, notes_sql.EXPORT_NOTES)
    if agent_notes:
        result.skip("agent_notes", len(agent_notes))
    for row in await notes.stores.read_pages(profile_key, notes_sql.EXPORT_NOTES):
        origin = f"notes:{row['id']}"
        if origin in done:
            result.already_copied += 1
            continue
        await mnemory.add_memory_tool(
            {
                "content": row["body"],
                "memory_type": NOTE_TO_MNEMORY_TYPE[row["kind"]],
                "role": "user",
                "infer": False,
                "labels": {ORIGIN_LABEL: origin},
            },
            agent_id=agent_id,
            user_email=user_email,
        )
        result.copied += 1
    logger.info(
        "notes copied to Mnemory",
        extra={"extra_data": {"agent_id": agent_id, **result.as_dict()}},
    )
    return result


async def _origin_refs(notes: NotesMemoryProvider, agent_id: str, user_email: str) -> set[str]:
    found: set[str] = set()
    for key in notes.keys(agent_id, user_email):
        rows = await notes.stores.read_pages(
            key, notes_sql.ORIGIN_REFS, page_rows=notes_sql.ORIGIN_REF_PAGE_ROWS
        )
        found.update(str(row["origin_ref"]) for row in rows)
    return found
