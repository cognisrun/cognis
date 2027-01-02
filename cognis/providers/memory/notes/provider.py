"""Notes memory: an agent's own notes and the person's profile, kept in Cognis artifacts.

No model runs here. The agent writes notes with the memory tools; the backend
stores them, searches them with BM25 over words and trigrams, and renders the
two prompt sections (About the person, Memory index) that a session records in
its prefix.
"""

from __future__ import annotations

import builtins
import hashlib
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from cognis.models.config import ProviderHealth
from cognis.providers.memory.notes import sql
from cognis.providers.memory.notes.store import NotesStoreError, NotesStores, StoreKey
from cognis.runtime_context import current_agent_id, current_memory_subject, current_user_email

logger = logging.getLogger(__name__)

PROJECT_NOTE_DAYS = 30
MAX_BATCH = 20
MIN_EVIDENCE_CHARS = 8
MAX_SEARCH_RESULTS = 20
# An idle pass also consolidates when a section is this full, or when this
# long has passed since the last consolidation (or the oldest live note).
CONSOLIDATE_FILL = 0.8
CONSOLIDATE_AFTER = timedelta(days=7)


def consolidation_due(usage: dict[str, Any], now: datetime) -> bool:
    """Whether the notes that ``usage`` describes need a consolidation pass."""
    if usage["index_chars"] > CONSOLIDATE_FILL * usage["index_budget_chars"]:
        return True
    if usage["profile_chars"] > CONSOLIDATE_FILL * usage["profile_budget_chars"]:
        return True
    since = usage.get("last_consolidated") or usage.get("first_written")
    if not since:
        return False
    return now - datetime.fromisoformat(str(since)) > CONSOLIDATE_AFTER


def needs_the_persons_words(where: str) -> NotesStoreError:
    """The refusal of agent wording for a note about the person."""
    return NotesStoreError(
        "memory_evidence_not_found",
        f"{where}: a note about the person must be the person's own words: give evidence "
        f"quoting at least {MIN_EVIDENCE_CHARS} characters they wrote in this conversation. "
        "Save it as your own note (about=agent) if you inferred it.",
    )


@dataclass(frozen=True, slots=True)
class NoteInput:
    """One note to save; validated by the tool layer.

    A stated note's ``body`` is the person's verbatim words; ``title`` is the
    agent's optional label for them.
    """

    kind: str
    body: str
    about_person: bool
    source: str
    stated: bool
    aliases: tuple[str, ...] = ()
    title: str | None = None
    evidence: str | None = None
    evidence_event: str | None = None
    expires_days: int | None = None
    origin_ref: str | None = None


def note_expiry(kind: str, expires_days: int | None, *, stated: bool) -> int | None:
    """Days until a new note expires.

    Project notes expire after ``PROJECT_NOTE_DAYS``; only a stated note (the
    person's own words) may keep one longer. Other kinds may set any expiry.
    """
    if kind != "project":
        return expires_days
    if expires_days is None:
        return PROJECT_NOTE_DAYS
    return expires_days if stated else min(expires_days, PROJECT_NOTE_DAYS)


def note_id(call_id: str, index: int) -> str:
    """A short id that the same call always produces again (replays, rebases)."""
    return "n" + hashlib.sha256(f"{call_id}:{index}".encode()).hexdigest()[:9]


def _search_text(body: str, title: str | None, aliases: tuple[str, ...]) -> str:
    return " ".join((body, title or "", *aliases))


class NotesMemoryProvider:
    """The ``notes`` memory backend."""

    def __init__(self, stores: NotesStores) -> None:
        self.stores = stores

    # -- keys ------------------------------------------------------------

    @staticmethod
    def keys(agent_id: str, user_email: str) -> tuple[StoreKey, StoreKey]:
        """The agent's store and the person's profile."""
        return StoreKey(user_email, agent_id), StoreKey(user_email, None)

    # -- writes ----------------------------------------------------------

    async def add(
        self, agent_id: str, user_email: str, notes: list[NoteInput], *, call_id: str
    ) -> list[dict[str, Any]]:
        """Save ``notes`` of one store in one write and return their ids in order.

        The write is refused whole when it would exceed the store's budget. A
        batch for both stores is refused before anything is written.
        """
        if not notes or len(notes) > MAX_BATCH:
            raise NotesStoreError(
                "memory_invalid_arguments", f"Save between 1 and {MAX_BATCH} notes per call."
            )
        if len({note.about_person for note in notes}) > 1:
            raise NotesStoreError(
                "memory_mixed_stores",
                "Save notes about the person and your own notes in separate calls.",
            )
        agent_key, profile_key = self.keys(agent_id, user_email)
        key = profile_key if notes[0].about_person else agent_key
        about = "person" if key.profile else "agent"
        statements: list[str] = []
        params: dict[str, Any] = {}
        saved: list[dict[str, Any]] = []
        for index, note in enumerate(notes):
            prefix = f"n{index}_"
            identifier = note_id(call_id, index)
            statements.extend(sql.insert_note(prefix))
            params.update(
                {
                    f"{prefix}id": identifier,
                    f"{prefix}kind": note.kind,
                    f"{prefix}body": note.body,
                    f"{prefix}title": note.title,
                    f"{prefix}aliases": list(note.aliases),
                    f"{prefix}source": note.source,
                    f"{prefix}stated": note.stated,
                    f"{prefix}evidence": note.evidence,
                    f"{prefix}evidence_event": note.evidence_event,
                    f"{prefix}expires_days": note_expiry(
                        note.kind, note.expires_days, stated=note.stated
                    ),
                    f"{prefix}origin_ref": note.origin_ref,
                    f"{prefix}text": _search_text(note.body, note.title, note.aliases),
                }
            )
            saved.append({"id": identifier, "about": about})
        statements.append(sql.budget_check(key.profile))
        await self.stores.write(
            key,
            statements,
            params,
            call_id=f"{call_id}:{'profile' if key.profile else 'agent'}",
            commit=f"memory: add {len(notes)}",
        )
        return saved

    async def update(
        self,
        agent_id: str,
        user_email: str,
        identifier: str,
        *,
        call_id: str,
        expected_revision: int | None,
        body: str | None = None,
        evidence: str | None = None,
        evidence_event: str | None = None,
        title: str | None = None,
        aliases: tuple[str, ...] | None = None,
        kind: str | None = None,
        verified: bool = False,
        expires_days: int | None = None,
        contradicts: str | None = None,
        superseded_by: str | None = None,
        reason: str | None = None,
    ) -> dict[str, Any]:
        """Change one note; its previous text is kept in its history.

        A new body carries its own provenance: stated with ``evidence`` (which the
        caller verified, and which is then the body), otherwise the agent's own
        wording, which the person's profile refuses. A title is only for a note
        that holds the person's words. Expiry follows the note's resulting kind
        (``note_expiry``).
        """
        key = await self._key_of(agent_id, user_email, identifier)
        stated = evidence is not None
        if key.profile and body is not None and not stated:
            raise needs_the_persons_words("Update")
        params = {
            "u_id": identifier,
            "u_expected_revision": expected_revision,
            "u_body": body,
            "u_source": "user" if stated else "agent",
            "u_stated": stated,
            "u_evidence": evidence,
            "u_evidence_event": evidence_event,
            "u_title": title.strip() or None if title is not None else None,
            "u_project_days": PROJECT_NOTE_DAYS,
            "u_may_extend": stated,
            "u_aliases": list(aliases) if aliases is not None else None,
            "u_kind": kind,
            "u_verified": verified,
            "u_expires_days": expires_days,
            "u_contradicts": contradicts,
            "u_superseded_by": superseded_by,
            "u_reason": reason,
        }
        await self.stores.write(
            key,
            [*sql.update_note("u_"), sql.budget_check(key.profile)],
            params,
            call_id=call_id,
            commit="memory: update",
        )
        notes = await self.get(agent_id, user_email, [identifier])
        return notes[0]

    async def delete(
        self, agent_id: str, user_email: str, identifier: str, *, call_id: str
    ) -> None:
        """Delete one note and its history."""
        key = await self._key_of(agent_id, user_email, identifier)
        await self.stores.write(
            key, sql.delete_note(), {"id": identifier}, call_id=call_id, commit="memory: delete"
        )

    async def mark_consolidated(self, agent_id: str, user_email: str, *, call_id: str) -> None:
        """Record a consolidation of the agent's store and purge long-decayed notes.

        Notes superseded or expired more than ``sql.PURGE_DECAYED_DAYS`` ago are
        removed with their history from both stores.
        """
        key, profile_key = self.keys(agent_id, user_email)
        await self.stores.write(
            key,
            [*sql.PURGE_DECAYED, sql.MARK_CONSOLIDATED],
            {},
            call_id=call_id,
            commit="memory: consolidated",
        )
        if await self.stores.read(profile_key, sql.DECAYED_COUNT) != [{"n": 0}]:
            await self.stores.write(
                profile_key,
                sql.PURGE_DECAYED,
                {},
                call_id=f"{call_id}:profile",
                commit="memory: purge decayed",
            )

    # -- reads -----------------------------------------------------------

    async def search(
        self,
        agent_id: str,
        user_email: str,
        queries: list[str],
        *,
        limit: int = 8,
        kind: str | None = None,
        source: str | None = None,
        include_decayed: bool = False,
    ) -> list[dict[str, Any]]:
        """Notes of both stores ranked for ``queries``, best first."""
        queries = [q for q in queries if q.strip()]
        if not queries:
            return []
        limit = max(1, min(limit, MAX_SEARCH_RESULTS))
        params = {"queries": queries, "limit": limit, "kind": kind, "source": source}
        found: list[dict[str, Any]] = []
        for key in self.keys(agent_id, user_email):
            rows = await self.stores.read(
                key, sql.search(include_decayed=include_decayed), params, partial=True
            )
            found.extend(_present(row, key) for row in rows)
        found.sort(key=lambda row: row["score"], reverse=True)
        return found[:limit]

    async def list(
        self,
        agent_id: str,
        user_email: str,
        *,
        limit: int = 20,
        kind: str | None = None,
        source: str | None = None,
        include_decayed: bool = False,
    ) -> list[dict[str, Any]]:
        """Newest notes of both stores."""
        limit = max(1, min(limit, 100))
        params = {"limit": limit, "kind": kind, "source": source}
        found: list[dict[str, Any]] = []
        for key in self.keys(agent_id, user_email):
            rows = await self.stores.read(
                key, sql.list_notes(include_decayed=include_decayed), params, partial=True
            )
            found.extend(_present(row, key) for row in rows)
        found.sort(key=lambda row: str(row["written"]), reverse=True)
        return found[:limit]

    async def get(
        self, agent_id: str, user_email: str, ids: builtins.list[str]
    ) -> builtins.list[dict[str, Any]]:
        """Notes with these ids, from either store."""
        found: list[dict[str, Any]] = []
        for key in self.keys(agent_id, user_email):
            rows = await self.stores.read(key, sql.GET_NOTES, {"ids": ids})
            found.extend(_present(row, key) for row in rows)
        return found

    async def usage(self, agent_id: str, user_email: str) -> dict[str, Any]:
        """Sizes against the budgets and the last consolidation of the agent's store."""
        agent_key, profile_key = self.keys(agent_id, user_email)
        agent_rows = await self.stores.read(agent_key, sql.USAGE)
        profile_rows = await self.stores.read(profile_key, sql.USAGE)
        agent_usage = agent_rows[0] if agent_rows else {}
        profile_usage = profile_rows[0] if profile_rows else {}
        return {
            "notes": int(agent_usage.get("live") or 0),
            "profile_notes": int(profile_usage.get("live") or 0),
            "index_chars": int(agent_usage.get("index_chars") or 0),
            "index_budget_chars": sql.INDEX_BUDGET_CHARS,
            "profile_chars": int(profile_usage.get("profile_chars") or 0),
            "profile_budget_chars": sql.PROFILE_BUDGET_CHARS,
            "last_consolidated": agent_usage.get("last_consolidated"),
            "first_written": agent_usage.get("first_written"),
        }

    async def render_sections(self, agent_id: str, user_email: str) -> str | None:
        """The About the person and Memory index sections, or None when both are empty."""
        agent_key, profile_key = self.keys(agent_id, user_email)
        profile = await self.stores.read_pages(profile_key, sql.SECTION_ROWS)
        notes = await self.stores.read_pages(agent_key, sql.SECTION_ROWS)
        parts: list[str] = []
        if profile:
            parts.append("## About the person\n" + "\n".join(map(_profile_line, profile)))
        if notes:
            lines = [_index_line(row) for row in notes]
            parts.append(
                "## Memory index\n"
                "One line per note. Read a note in full with memory_search or memory_list.\n"
                + "\n".join(lines)
            )
        return "\n\n".join(parts) or None

    async def _key_of(self, agent_id: str, user_email: str, identifier: str) -> StoreKey:
        for key in self.keys(agent_id, user_email):
            if await self.stores.read(key, sql.GET_NOTES, {"ids": [identifier]}):
                return key
        raise NotesStoreError("memory_not_found", f"No note has the id {identifier!r}.")

    # -- MemoryProvider --------------------------------------------------

    async def load_session_identity(
        self,
        *,
        session_id: str | None = None,
        labels: dict[str, Any] | None = None,
        context: str | None = None,
    ) -> dict[str, Any]:
        """The recorded prompt sections for the agent and person of this turn."""
        agent_id = current_agent_id.get()
        user_email = current_memory_subject.get() or current_user_email.get()
        if not agent_id or not user_email:
            return {}
        return {"core_memories": await self.render_sections(agent_id, user_email)}

    async def recall(self, query: str, **_: Any) -> dict[str, Any]:
        """Notes memory has no automatic recall; the index is in the prompt."""
        return {}

    async def bootstrap_agent(self, agent: Any) -> None:
        """Stores are created on the first write."""

    async def replace_bootstrap_identity(self, agent: Any, *_: Any, **__: Any) -> None:
        """Notes memory keeps no copy of the agent's identity."""

    async def health(self) -> ProviderHealth:
        """Notes memory uses the artifact store and data evaluation; both report their own health."""
        return ProviderHealth(name="notes-memory", status="ok", latency_ms=0)

    async def aclose(self) -> None:
        """Nothing to close."""


def _one_line(text: str) -> str:
    """``text`` with every run of whitespace, line breaks included, as one space, so a
    stored note can never start another line of a prompt section."""
    return " ".join(text.split())


def _quoted(text: str) -> str:
    """``text`` in double quotes, with its own quotes and backslashes escaped so it
    cannot close them early."""
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _index_line(row: dict[str, Any]) -> str:
    """One line of the Memory index. Every line says whose words it shows, with the
    text quoted, so a body or title that looks like the person's words stays the
    agent's: ``the person said: "…"``, ``agent's label: "…"`` or ``(inferred) "…"``.

    ``sql.INDEX_LINE_CHARS`` counts at most this many characters for the budget.
    """
    text = _one_line(str(row["title"] or row["body"]))
    if len(text) > sql.INDEX_LINE_BODY_CHARS:
        text = text[: sql.INDEX_LINE_BODY_CHARS - 1] + "…"
    if row["title"]:
        whose = "agent's label:"
    elif row["stated"]:
        whose = "the person said:"
    else:
        whose = "(inferred)"
    return f"- {row['id']} ({row['kind']}) {whose} {_quoted(text)}"


def _profile_line(row: dict[str, Any]) -> str:
    """One line of About the person: the person's words quoted as theirs, with the
    agent's label marked as the agent's; inferred notes marked as inferred.

    Storage keeps the words verbatim; only this rendering is on one line.
    ``sql.PROFILE_LINE_CHARS`` counts at most this many characters for the budget.
    """
    if not row["stated"]:
        return f"- (inferred) {_one_line(row['body'])}"
    label = f" (agent's label: {_quoted(_one_line(row['title']))})" if row["title"] else ""
    return f"- The person said: {_quoted(_one_line(row['body']))}{label}"


def _present(row: dict[str, Any], key: StoreKey) -> dict[str, Any]:
    """A note as the memory tools show it."""
    shown = {
        "id": row["id"],
        "about": "person" if key.profile else "agent",
        "kind": row["kind"],
        "body": row["body"],
        "aliases": list(row.get("aliases") or []),
        "source": row["source"],
        "stated": bool(row["stated"]),
        "written": row["written"],
        "verified": row.get("verified"),
        "expires": row.get("expires"),
        "revision": row["revision"],
    }
    for optional in ("title", "superseded_by", "contradicts", "score"):
        if row.get(optional) is not None:
            shown[optional] = row[optional]
    return shown
