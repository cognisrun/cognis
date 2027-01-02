"""Memory tools of the notes backend: their schemas and their handler.

They keep the shared ``memory_*`` names, so profiles, allowlists and the
router treat them as memory tools; the schemas are the backend's own.

The controller, never the model, decides a note's provenance. A note is
``stated`` (``source=user``) only when its ``evidence`` quotes a message that
the controller marked as written by the memory subject (the person in their own
chat, or a verified channel sender). A stated note's body IS that quote, taken
verbatim from the message, with a reference to it; the agent may add a short
``title`` in its own words, which is always shown as the agent's. No lexical
check decides whether some other text follows from a quote. Notes about the
person must be stated. Any other note is the agent's own (``source=agent``).
A new body through memory_update is the agent's wording unless new evidence is
given, and the person's profile takes no agent wording. Agents delete one note
at a time; removing many is for the person in the Library.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from cognis import json_codec as json
from cognis.core.tool_arguments import validate_tool_arguments
from cognis.models.tool import NativeToolDefinition as ToolDefinition
from cognis.models.tool import ToolResult, ToolSource
from cognis.providers.memory.notes import sql
from cognis.providers.memory.notes.provider import (
    MAX_BATCH,
    MIN_EVIDENCE_CHARS,
    NoteInput,
    NotesMemoryProvider,
    needs_the_persons_words,
)
from cognis.providers.memory.notes.store import NotesStoreError

MAX_BODY_CHARS = 600
MAX_EVIDENCE_CHARS = 600
MAX_TITLE_CHARS = 80
MAX_QUERY_CHARS = 200
# The schema's ``maxLength`` limits also bound every text to four times as many
# UTF-8 bytes, which keeps queries, aliases and the trigram terms they generate
# small.
MAX_ALIAS_CHARS = 60
# A title is one line: no control characters (line breaks and tabs included) and
# no Unicode line or paragraph separators.
_TITLE = {
    "type": "string",
    "maxLength": MAX_TITLE_CHARS,
    "pattern": r"^[^\x00-\x1f\x7f-\x9f\u2028\u2029]*$",
}


@dataclass(frozen=True, slots=True)
class SubjectMessage:
    """A message the controller marked as written by the memory subject."""

    event_ref: str
    text: str


_SOURCE = ToolSource(type="builtin")
_NOTE_ID = {"type": "string", "pattern": "^n[0-9a-f]{9}$", "examples": ["n0123456ab"]}

NOTES_SEARCH_TOOL = ToolDefinition(
    name="memory_search",
    description=(
        "Search your notes and the notes about the person. Give several short phrasings of one "
        "lookup (different words, both languages); results rank notes that match many of them. "
        "Returns full notes, best first."
    ),
    parameters={
        "type": "object",
        "properties": {
            "queries": {
                "type": "array",
                "items": {"type": "string", "maxLength": MAX_QUERY_CHARS},
                "minItems": 1,
                "maxItems": 5,
                "description": "One to five phrasings of what you look for.",
            },
            "kind": {"type": "string", "enum": list(sql.KINDS)},
            "source": {"type": "string", "enum": list(sql.SOURCES)},
            "limit": {"type": "integer", "minimum": 1, "maximum": 20},
            "include_decayed": {
                "type": "boolean",
                "description": "Also return expired and superseded notes.",
            },
        },
        "required": ["queries"],
        "additionalProperties": False,
    },
    source=_SOURCE,
    category="memory",
    read_only=True,
    timeout_seconds=30,
)

NOTES_LIST_TOOL = ToolDefinition(
    name="memory_list",
    description="List notes, newest first, or read notes by id.",
    parameters={
        "type": "object",
        "properties": {
            "ids": {"type": "array", "items": _NOTE_ID, "maxItems": 50},
            "kind": {"type": "string", "enum": list(sql.KINDS)},
            "source": {"type": "string", "enum": list(sql.SOURCES)},
            "limit": {"type": "integer", "minimum": 1, "maximum": 100},
            "include_decayed": {"type": "boolean"},
        },
        "additionalProperties": False,
    },
    source=_SOURCE,
    category="memory",
    read_only=True,
    timeout_seconds=30,
)

NOTES_ADD_TOOL = ToolDefinition(
    name="memory_add",
    description=(
        "Save one or more notes of one store in one call. A note is either the person's own "
        "words or yours. For the person's words give evidence: the exact words they wrote "
        "in this conversation, which become the note as they wrote them; add a short title "
        "in your words if the quote needs one. For your own note give body. about=person "
        "notes go to the person's profile, shared with all their agents, and are always the "
        "person's own words. Everything else is your own note (about=agent): decisions, "
        "procedures, lessons, project state. Keep each note to one fact. Project notes "
        "expire after 30 days; a longer expires_days needs evidence. A save that would "
        "overflow the prompt budget is refused whole: consolidate first."
    ),
    parameters={
        "type": "object",
        "properties": {
            "notes": {
                "type": "array",
                "minItems": 1,
                "maxItems": MAX_BATCH,
                "items": {
                    "type": "object",
                    "properties": {
                        "about": {"type": "string", "enum": ["person", "agent"]},
                        "kind": {"type": "string", "enum": list(sql.KINDS)},
                        "body": {
                            "type": "string",
                            "maxLength": MAX_BODY_CHARS,
                            "description": "Your own note, in your words. Not with evidence.",
                        },
                        "evidence": {
                            "type": "string",
                            "maxLength": MAX_EVIDENCE_CHARS,
                            "description": "The person's exact words; the whole sentence they are in becomes the note.",
                        },
                        "title": {
                            **_TITLE,
                            "description": "With evidence only: a short one-line label in "
                            "your words.",
                        },
                        "aliases": {
                            "type": "array",
                            "items": {"type": "string", "maxLength": MAX_ALIAS_CHARS},
                            "maxItems": 5,
                            "description": "Other words a later search may use.",
                        },
                        "expires_days": {"type": "integer", "minimum": 1, "maximum": 3650},
                    },
                    "required": ["about", "kind"],
                    "additionalProperties": False,
                },
            },
        },
        "required": ["notes"],
        "additionalProperties": False,
    },
    source=_SOURCE,
    category="memory",
    read_only=False,
    timeout_seconds=30,
)

NOTES_UPDATE_TOOL = ToolDefinition(
    name="memory_update",
    description=(
        "Change one note; the previous text stays in its history. Pass the note's revision as "
        "expected_revision so an edit made meanwhile is not overwritten. Replace the text "
        "with evidence (the person's exact words, which become the note) or with body (your "
        "own wording; not for notes about the person). title labels a note that holds the "
        "person's words. Mark a note wrong with contradicts, or replaced with superseded_by "
        "(the id of the newer note). A project note's expires_days beyond 30 needs evidence."
    ),
    parameters={
        "type": "object",
        "properties": {
            "id": _NOTE_ID,
            "expected_revision": {"type": "integer", "minimum": 1},
            "body": {"type": "string", "maxLength": MAX_BODY_CHARS},
            "evidence": {
                "type": "string",
                "maxLength": MAX_EVIDENCE_CHARS,
                "description": "The person's exact words; the whole sentence they are in becomes the note.",
            },
            "title": _TITLE,
            "kind": {"type": "string", "enum": list(sql.KINDS)},
            "aliases": {
                "type": "array",
                "items": {"type": "string", "maxLength": MAX_ALIAS_CHARS},
                "maxItems": 5,
            },
            "verified": {
                "type": "boolean",
                "description": "You checked that the note is still true.",
            },
            "expires_days": {"type": "integer", "minimum": 1, "maximum": 3650},
            "contradicts": {"type": "string", "description": "Why the note is wrong."},
            "superseded_by": _NOTE_ID,
            "reason": {"type": "string"},
        },
        "required": ["id", "expected_revision"],
        "additionalProperties": False,
    },
    source=_SOURCE,
    category="memory",
    read_only=False,
    timeout_seconds=30,
)

NOTES_DELETE_TOOL = ToolDefinition(
    name="memory_delete",
    description=(
        "Delete one note by id, with its history. To remove many notes, ask the person to "
        "do it in the Library."
    ),
    parameters={
        "type": "object",
        "properties": {"id": _NOTE_ID},
        "required": ["id"],
        "additionalProperties": False,
    },
    source=_SOURCE,
    category="memory",
    read_only=False,
    timeout_seconds=30,
)

NOTES_TOOLS: tuple[ToolDefinition, ...] = (
    NOTES_SEARCH_TOOL,
    NOTES_LIST_TOOL,
    NOTES_ADD_TOOL,
    NOTES_UPDATE_TOOL,
    NOTES_DELETE_TOOL,
)


@dataclass(frozen=True, slots=True)
class Evidence:
    """A quote the controller found in one of the subject's messages."""

    quote: str
    event_ref: str


def _fold_with_map(text: str) -> tuple[str, list[int]]:
    """Lower case without accents and with single spaces, and each folded
    character's index in ``text``, so a match maps back to the original words."""
    folded: list[str] = []
    origin: list[int] = []
    for index, char in enumerate(text):
        if char.isspace():
            if folded and folded[-1] != " ":
                folded.append(" ")
                origin.append(index)
            continue
        for part in unicodedata.normalize("NFKD", char.casefold()):
            if not unicodedata.combining(part):
                folded.append(part)
                origin.append(index)
    return "".join(folded), origin


_LINE_BREAKS = frozenset("\n\r\v\f\x1c\x1d\x1e\x85\u2028\u2029")
_SENTENCE_ENDS = frozenset(".!?")


def _ends_sentence(text: str, index: int) -> bool:
    """Whether ``text[index]`` ends a sentence: a line break, or . ! ? before a space
    or the end of the text."""
    char = text[index]
    if char in _LINE_BREAKS:
        return True
    return char in _SENTENCE_ENDS and (index + 1 == len(text) or text[index + 1].isspace())


def _sentence_around(text: str, start: int, end: int) -> str:
    """The whole sentence or sentences of ``text`` that ``text[start:end]`` is part of,
    so a quote cannot drop the words around it ("I don't like coffee" is never
    stored as "like coffee")."""
    while start > 0 and not _ends_sentence(text, start - 1):
        start -= 1
    while end < len(text) and not _ends_sentence(text, end - 1):
        end += 1
    return text[start:end].strip()


def find_evidence(quote: str, messages: Iterable[SubjectMessage]) -> Evidence | None:
    """The subject's own sentence that ``quote`` names, taken verbatim from the message."""
    wanted = _fold_with_map(quote)[0].strip("\"'„“”‚‘’ ")
    if len(wanted) < MIN_EVIDENCE_CHARS:
        return None
    for message in messages:
        folded, origin = _fold_with_map(message.text)
        start = folded.find(wanted)
        if start >= 0:
            end = origin[start + len(wanted) - 1] + 1
            sentence = _sentence_around(message.text, origin[start], end)
            return Evidence(sentence, message.event_ref)
    return None


def _error(code: str, message: str) -> ToolResult:
    return ToolResult(
        output=json.dumps({"error": code, "message": message}),
        is_error=True,
        metadata={"error_code": code},
    )


def _evidence_of(
    raw: dict[str, Any], messages: list[SubjectMessage], where: str
) -> Evidence | None:
    quote = raw.get("evidence")
    if not quote:
        return None
    found = find_evidence(quote, messages)
    if found is None:
        raise NotesStoreError(
            "memory_evidence_not_found",
            f"{where}: evidence must quote at least {MIN_EVIDENCE_CHARS} characters the person "
            "wrote in this conversation. Leave evidence out if you inferred it.",
        )
    if len(found.quote) > MAX_EVIDENCE_CHARS:
        raise NotesStoreError(
            "memory_invalid_arguments",
            f"{where}: the person's sentence with this quote is longer than "
            f"{MAX_EVIDENCE_CHARS} characters; note it in your own words instead.",
        )
    return found


def _text_of(
    raw: dict[str, Any], messages: list[SubjectMessage], where: str, *, required: bool
) -> tuple[str | None, Evidence | None]:
    """The note text of ``raw``: the person's verbatim words, or the agent's body."""
    evidence = _evidence_of(raw, messages, where)
    if evidence is not None and raw.get("body") is not None:
        raise NotesStoreError(
            "memory_invalid_arguments",
            f"{where}: with evidence, the note is the person's own words; leave body out and "
            "put your summary in title.",
        )
    if evidence is not None:
        return evidence.quote, evidence
    body = (raw.get("body") or "").strip() or None
    if required and body is None:
        raise NotesStoreError(
            "memory_invalid_arguments", f"{where}: give body (your note) or evidence."
        )
    return body, None


def _title_of(raw: dict[str, Any], where: str) -> str | None:
    """The agent's one-line label, or None when ``raw`` gives none."""
    title = raw.get("title")
    if title is None:
        return None
    if any(unicodedata.category(char) in {"Cc", "Zl", "Zp"} for char in title):
        raise NotesStoreError(
            "memory_invalid_arguments",
            f"{where}: title is one line without line breaks, tabs or control characters.",
        )
    return str(title)


def _notes(arguments: dict[str, Any], messages: list[SubjectMessage]) -> list[NoteInput]:
    notes: list[NoteInput] = []
    for index, raw in enumerate(arguments["notes"]):
        where = f"Note {index}"
        about_person = raw["about"] == "person"
        if about_person and not raw.get("evidence"):
            raise needs_the_persons_words(where)
        body, evidence = _text_of(raw, messages, where, required=True)
        assert body is not None
        title = _title_of(raw, where)
        if evidence is None and title is not None:
            raise NotesStoreError(
                "memory_invalid_arguments",
                f"{where}: title labels the person's words; give it with evidence.",
            )
        notes.append(
            NoteInput(
                kind=raw["kind"],
                body=body,
                about_person=about_person,
                source="user" if evidence else "agent",
                stated=evidence is not None,
                title=(title or "").strip() or None,
                aliases=tuple(raw.get("aliases") or ()),
                evidence=evidence.quote if evidence else None,
                evidence_event=evidence.event_ref if evidence else None,
                expires_days=raw.get("expires_days"),
            )
        )
    return notes


async def handle_notes_tool(
    tool_name: str,
    arguments: dict[str, Any],
    *,
    memory: NotesMemoryProvider,
    agent_id: str,
    user_email: str,
    call_id: str,
    user_messages: list[SubjectMessage],
) -> ToolResult:
    """Validate and run one notes memory tool."""
    definition = next((tool for tool in NOTES_TOOLS if tool.name == tool_name), None)
    if definition is None:
        return _error("memory_capability_unsupported", f"{tool_name} is not a notes memory tool.")
    invalid = validate_tool_arguments(tool_name, arguments, schema=definition.parameters)
    if invalid is not None:
        return ToolResult(
            output=json.dumps(invalid.as_tool_result()),
            is_error=True,
            metadata={"error_code": "invalid_tool_arguments"},
        )
    try:
        if tool_name == "memory_search":
            found = await memory.search(
                agent_id,
                user_email,
                list(arguments["queries"]),
                limit=arguments.get("limit", 8),
                kind=arguments.get("kind"),
                source=arguments.get("source"),
                include_decayed=bool(arguments.get("include_decayed")),
            )
            return ToolResult(output=json.dumps({"notes": found}, default=str))
        if tool_name == "memory_list":
            if arguments.get("ids"):
                found = await memory.get(agent_id, user_email, list(arguments["ids"]))
            else:
                found = await memory.list(
                    agent_id,
                    user_email,
                    limit=arguments.get("limit", 20),
                    kind=arguments.get("kind"),
                    source=arguments.get("source"),
                    include_decayed=bool(arguments.get("include_decayed")),
                )
            usage = await memory.usage(agent_id, user_email)
            return ToolResult(output=json.dumps({"notes": found, "usage": usage}, default=str))
        if tool_name == "memory_add":
            saved = await memory.add(
                agent_id, user_email, _notes(arguments, user_messages), call_id=call_id
            )
            return ToolResult(output=json.dumps({"saved": saved}))
        if tool_name == "memory_update":
            title = _title_of(arguments, "Update")
            body, evidence = _text_of(arguments, user_messages, "Update", required=False)
            updated = await memory.update(
                agent_id,
                user_email,
                arguments["id"],
                call_id=call_id,
                expected_revision=arguments["expected_revision"],
                body=body,
                evidence=evidence.quote if evidence else None,
                evidence_event=evidence.event_ref if evidence else None,
                title=title,
                aliases=tuple(arguments["aliases"]) if "aliases" in arguments else None,
                kind=arguments.get("kind"),
                verified=bool(arguments.get("verified")),
                expires_days=arguments.get("expires_days"),
                contradicts=arguments.get("contradicts"),
                superseded_by=arguments.get("superseded_by"),
                reason=arguments.get("reason"),
            )
            return ToolResult(output=json.dumps({"note": updated}, default=str))
        if tool_name == "memory_delete":
            await memory.delete(agent_id, user_email, arguments["id"], call_id=call_id)
            return ToolResult(output=json.dumps({"deleted": arguments["id"]}))
    except NotesStoreError as exc:
        return _error(exc.code, exc.message)
    raise AssertionError(f"unhandled notes tool {tool_name}")
