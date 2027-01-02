"""SQL of a notes memory store.

The notes backend owns this schema; nothing outside the backend (prompts, tools,
other components) refers to its tables. Every statement runs through
``controller_sql`` against one store attached as ``s``, with bound parameters
only. Statements are constants, so a write that is rebased onto a newer store
revision runs the same statements again.
"""

from __future__ import annotations

SCHEMA_VERSION = 1

KINDS = ("preference", "fact", "decision", "procedure", "project")
SOURCES = ("user", "agent", "external")

# Rendered-size budgets, in characters (about four per token). A write that would
# exceed one is refused inside its own transaction, so nothing is published.
PROFILE_BUDGET_CHARS = 6000
INDEX_BUDGET_CHARS = 12000
INDEX_LINE_BODY_CHARS = 100

SCHEMA = [
    f"""CREATE TABLE notes(
  id VARCHAR PRIMARY KEY,
  kind VARCHAR NOT NULL CHECK (kind IN {KINDS!r}),
  body VARCHAR NOT NULL,
  title VARCHAR,
  aliases VARCHAR[] NOT NULL DEFAULT [],
  source VARCHAR NOT NULL CHECK (source IN {SOURCES!r}),
  stated BOOLEAN NOT NULL,
  evidence VARCHAR,
  evidence_event VARCHAR,
  written TIMESTAMPTZ NOT NULL,
  verified TIMESTAMPTZ,
  expires TIMESTAMPTZ,
  superseded_by VARCHAR,
  contradicts VARCHAR,
  origin_ref VARCHAR,
  revision INTEGER NOT NULL)""",
    """CREATE TABLE note_history(
  note_id VARCHAR NOT NULL, revision INTEGER NOT NULL, body VARCHAR NOT NULL,
  aliases VARCHAR[] NOT NULL, changed TIMESTAMPTZ NOT NULL, reason VARCHAR)""",
    "CREATE TABLE note_terms(note_id VARCHAR NOT NULL, term VARCHAR NOT NULL, "
    "field VARCHAR NOT NULL, tf INTEGER NOT NULL)",
    "CREATE TABLE meta(key VARCHAR PRIMARY KEY, value VARCHAR)",
    f"INSERT INTO meta VALUES ('schema_version', '{SCHEMA_VERSION}')",
]

# A note is live while it is neither superseded nor expired.
LIVE = "superseded_by IS NULL AND (expires IS NULL OR expires > now())"

_WORDS = "(SELECT unnest(regexp_split_to_array(lower(strip_accents({text})), '[^a-z0-9]+')) AS w)"
# Search terms of one word: the word itself and, for words of three to
# ``TRIGRAM_WORD_CHARS`` letters, its padded trigrams, so inflected forms
# ("manželce", "Prahy") still match; longer words (tokens, hashes) add no trigrams.
TRIGRAM_WORD_CHARS = 32
_TERMS_OF_W = (
    "[struct_pack(term := w, field := 'w')] || CASE WHEN length(w) BETWEEN 3 AND "
    f"{TRIGRAM_WORD_CHARS} THEN "
    "list_transform(range(1, length(w) + 2), "
    "i -> struct_pack(term := substr('  ' || w || ' ', i, 3), field := 't')) ELSE [] END"
)


def index_terms(note_id: str, text: str) -> str:
    """Insert the search terms of ``text`` (parameter names) for ``note_id``.

    Nothing is indexed when the note was not inserted (``insert_note`` skips a
    note whose origin is already in the store).
    """
    return (
        f"INSERT INTO s.note_terms SELECT ${note_id}, x.term, x.field, count(*)::INTEGER FROM ("
        f" SELECT unnest({_TERMS_OF_W}) AS x FROM {_WORDS.format(text='$' + text)}"
        f" WHERE length(w) >= 2 AND EXISTS (SELECT 1 FROM s.notes WHERE id = ${note_id}))"
        " GROUP BY x.term, x.field"
    )


def insert_note(p: str) -> list[str]:
    """Statements that add one note; its parameters are prefixed with ``p``.

    ``origin_ref`` is unique per store: a note whose origin is already there,
    superseded or not, is skipped, so an import never stores a memory twice.
    The check runs inside the write, against the revision the write commits on.
    """
    return [
        "INSERT INTO s.notes (id, kind, body, title, aliases, source, stated, evidence, "
        f"evidence_event, written, expires, origin_ref, revision) SELECT ${p}id, ${p}kind, "
        f"${p}body, ${p}title, ${p}aliases, ${p}source, ${p}stated, ${p}evidence, ${p}evidence_event, now(), "
        f"CASE WHEN ${p}expires_days IS NULL THEN NULL "
        f"ELSE now() + to_days(${p}expires_days::INTEGER) END, ${p}origin_ref, 1 "
        f"WHERE ${p}origin_ref IS NULL OR NOT EXISTS "
        f"(SELECT 1 FROM s.notes WHERE origin_ref = ${p}origin_ref)",
        index_terms(f"{p}id", f"{p}text"),
    ]


def _fail_unless(condition: str, code: str, message: str) -> str:
    return f"SELECT CASE WHEN NOT ({condition}) THEN error('{code}: {message}') END"


def require_revision(p: str) -> str:
    """Refuse when note ``${p}id`` is missing or not at ``${p}expected_revision``."""
    return (
        f"SELECT CASE WHEN (SELECT count(*) FROM s.notes WHERE id = ${p}id) = 0 "
        "THEN error('memory_not_found: No note has this id.') "
        f"WHEN ${p}expected_revision IS NOT NULL AND (SELECT revision FROM s.notes "
        f"WHERE id = ${p}id) <> ${p}expected_revision::INTEGER "
        "THEN error('memory_revision_conflict: The note changed since you read it. "
        "Search again and retry with its current revision.') END"
    )


def update_note(p: str) -> list[str]:
    """Statements that change note ``${p}id``, keeping its previous text in history."""
    return [
        require_revision(p),
        "INSERT INTO s.note_history SELECT id, revision, body, aliases, now(), "
        f"${p}reason FROM s.notes WHERE id = ${p}id",
        f"UPDATE s.notes SET body = coalesce(${p}body, body), "
        # A new body keeps none of the old provenance: the backend passes the
        # source, stated flag and evidence that the new text has.
        f"source = CASE WHEN ${p}body IS NULL THEN source ELSE ${p}source END, "
        f"stated = CASE WHEN ${p}body IS NULL THEN stated ELSE ${p}stated END, "
        f"evidence = CASE WHEN ${p}body IS NULL THEN evidence ELSE ${p}evidence END, "
        f"evidence_event = CASE WHEN ${p}body IS NULL THEN evidence_event "
        f"ELSE ${p}evidence_event END, "
        # The title labels the person's words; a new body brings its own.
        f"title = CASE WHEN ${p}body IS NULL THEN coalesce(${p}title, title) "
        f"ELSE ${p}title END, "
        f"aliases = coalesce(${p}aliases, aliases), kind = coalesce(${p}kind, kind), "
        f"verified = CASE WHEN ${p}verified THEN now() ELSE verified END, "
        # Expiry follows the resulting kind. A project note lives ${p}project_days
        # from a check, a change into the kind or an expiry it lacked; a longer
        # expiry needs stated evidence (${p}may_extend).
        f"expires = CASE WHEN coalesce(${p}kind, kind) = 'project' THEN (CASE "
        f"WHEN ${p}expires_days IS NOT NULL THEN now() + to_days((CASE WHEN ${p}may_extend "
        f"THEN ${p}expires_days ELSE least(${p}expires_days, ${p}project_days) END)::INTEGER) "
        f"WHEN ${p}verified OR kind <> 'project' OR expires IS NULL "
        f"THEN now() + to_days(${p}project_days::INTEGER) ELSE expires END) "
        f"WHEN ${p}expires_days IS NOT NULL THEN now() + to_days(${p}expires_days::INTEGER) "
        "ELSE expires END, "
        f"contradicts = coalesce(${p}contradicts, contradicts), "
        f"superseded_by = coalesce(${p}superseded_by, superseded_by), "
        f"revision = revision + 1 WHERE id = ${p}id",
        _fail_unless(
            f"(SELECT title IS NULL OR stated FROM s.notes WHERE id = ${p}id)",
            "memory_invalid_arguments",
            "title labels words of the person; this note is your own wording.",
        ),
        f"DELETE FROM s.note_terms WHERE note_id = ${p}id",
        "INSERT INTO s.note_terms SELECT n.id, x.term, x.field, count(*)::INTEGER FROM ("
        " SELECT id, unnest(regexp_split_to_array(lower(strip_accents("
        # array_to_string of an empty list is NULL.
        "body || ' ' || coalesce(title, '') || ' ' || "
        "coalesce(array_to_string(aliases, ' '), ''))), '[^a-z0-9]+')) AS w "
        f" FROM s.notes WHERE id = ${p}id) n, LATERAL (SELECT unnest({_TERMS_OF_W}) AS x) "
        "WHERE length(n.w) >= 2 GROUP BY n.id, x.term, x.field",
    ]


def delete_note() -> list[str]:
    """Statements that delete note ``$id`` with its terms and history."""
    return [
        "SELECT CASE WHEN (SELECT count(*) FROM s.notes WHERE id = $id) = 0 "
        "THEN error('memory_not_found: No note has this id.') END",
        "DELETE FROM s.note_terms WHERE note_id = $id",
        "DELETE FROM s.note_history WHERE note_id = $id",
        "DELETE FROM s.notes WHERE id = $id",
    ]


# Superseded or expired notes are purged this long after they decayed. A note
# superseded earlier than its last change counts from that change.
PURGE_DECAYED_DAYS = 90
_LONG_DECAYED = (
    f"(expires IS NOT NULL AND expires < now() - to_days({PURGE_DECAYED_DAYS})) OR "
    "(superseded_by IS NOT NULL AND coalesce((SELECT max(h.changed) FROM s.note_history h "
    f"WHERE h.note_id = id), written) < now() - to_days({PURGE_DECAYED_DAYS}))"
)
PURGE_DECAYED = [
    f"DELETE FROM s.note_terms WHERE note_id IN (SELECT id FROM s.notes WHERE {_LONG_DECAYED})",
    f"DELETE FROM s.notes WHERE {_LONG_DECAYED}",
    "DELETE FROM s.note_history WHERE note_id NOT IN (SELECT id FROM s.notes)",
]
DECAYED_COUNT = f"SELECT count(*) AS n FROM s.notes WHERE {_LONG_DECAYED}"


def _escapes(column: str) -> str:
    # The backslashes ``provider._quoted`` adds: one per quote or backslash.
    return f"(length({column}) - length(replace(replace({column}, '\"', ''), '\\', '')))"


# At most the length of one Memory index line (``provider._index_line``):
# '- <id> (<kind>) <whose> "<title or body up to 100 characters>"', where <whose> is
# "agent's label:" (14), "the person said:" (16) or "(inferred)" (10), quotes
# escaped. The rendering collapses whitespace, so it is never longer.
INDEX_LINE_CHARS = (
    "length(id) + length(kind) "
    f"+ least(length(coalesce(title, body)), {INDEX_LINE_BODY_CHARS}) "
    f"+ {_escapes('coalesce(title, body)')} + 9 "
    "+ CASE WHEN title IS NOT NULL THEN 14 WHEN stated THEN 16 ELSE 10 END"
)


def _index_line_chars() -> str:
    return f"coalesce(sum({INDEX_LINE_CHARS}), 0)"


# At most the length of one About the person line (``provider._profile_line``):
# '- The person said: "<body>" (agent\'s label: "<title>")' or '- (inferred) <body>',
# quotes escaped and whitespace collapsed.
PROFILE_LINE_CHARS = (
    f"CASE WHEN stated THEN length(body) + 21 + {_escapes('body')} "
    f"+ coalesce(length(title) + 20 + {_escapes('title')}, 0) "
    "ELSE length(body) + 13 END"
)


def budget_check(profile: bool) -> str:
    """Refuse the write when the store's rendered section would exceed its budget."""
    if profile:
        used = f"(SELECT coalesce(sum({PROFILE_LINE_CHARS}), 0) FROM s.notes WHERE {LIVE})"
        budget = PROFILE_BUDGET_CHARS
        section = "About the person"
    else:
        used = f"(SELECT {_index_line_chars()} FROM s.notes WHERE {LIVE})"
        budget = INDEX_BUDGET_CHARS
        section = "Memory index"
    return _fail_unless(
        f"{used} <= {budget}",
        "memory_budget_exceeded",
        f"Saving this would make the {section} section larger than its budget. Nothing was "
        "saved. Consolidate first: merge related notes with memory_update (superseded_by), "
        "delete obsolete ones or let stale project notes expire, then save again.",
    )


USAGE = (
    "SELECT (SELECT count(*) FROM s.notes WHERE " + LIVE + ") AS live, "
    "(SELECT count(*) FROM s.notes) AS total, "
    f"(SELECT {_index_line_chars()} FROM s.notes WHERE {LIVE}) AS index_chars, "
    f"(SELECT coalesce(sum({PROFILE_LINE_CHARS}), 0) FROM s.notes WHERE {LIVE}) "
    "AS profile_chars, "
    "(SELECT value FROM s.meta WHERE key = 'last_consolidated') AS last_consolidated, "
    "(SELECT strftime(min(written), '%Y-%m-%dT%H:%M:%SZ') FROM s.notes WHERE "
    + LIVE
    + ") AS first_written"
)

MARK_CONSOLIDATED = (
    "INSERT INTO s.meta VALUES "
    "('last_consolidated', strftime(now(), '%Y-%m-%dT%H:%M:%SZ')) "
    "ON CONFLICT (key) DO UPDATE SET value = excluded.value"
)

NOTE_COLUMNS = (
    "id, kind, body, title, aliases, source, stated, evidence, evidence_event, written, verified, "
    "expires, superseded_by, contradicts, origin_ref, revision"
)


# What the prompt sections render, in a total order so pages do not overlap.
SECTION_ROWS = (
    f"SELECT id, kind, body, title, stated FROM s.notes WHERE {LIVE} "
    "ORDER BY kind, written DESC, id"
)

GET_NOTES = f"SELECT {NOTE_COLUMNS} FROM s.notes WHERE list_contains($ids, id)"

# Where imported notes came from, superseded ones included, so an import never
# brings back a memory that was merged or corrected since.
ORIGIN_REFS = "SELECT origin_ref FROM s.notes WHERE origin_ref IS NOT NULL ORDER BY origin_ref, id"
# Origins are short ("mnemory:<uuid>"), so a page of this many stays far below the
# SQL worker's result limit.
ORIGIN_REF_PAGE_ROWS = 200

# Live notes to copy elsewhere, in a total order for paging.
EXPORT_NOTES = f"SELECT id, kind, body FROM s.notes WHERE {LIVE} ORDER BY written, id"


def list_notes(*, include_decayed: bool) -> str:
    """Notes filtered by optional ``$kind`` and ``$source``, newest first, up to ``$limit``."""
    live = "TRUE" if include_decayed else LIVE
    return (
        f"SELECT {NOTE_COLUMNS} FROM s.notes WHERE {live} "
        "AND ($kind IS NULL OR kind = $kind) AND ($source IS NULL OR source = $source) "
        "ORDER BY written DESC LIMIT $limit::INTEGER"
    )


def search(*, include_decayed: bool) -> str:
    """BM25 over words and trigrams for each query in ``$queries``, fused by rank.

    Word matches weigh twice as much as trigram matches. Each query is scored on
    its own and the rankings are combined with reciprocal rank fusion, so several
    phrasings of one lookup reinforce a note that all of them find. A note counts
    for a query only when it shares a whole word with it or at least 40% of the
    query's trigrams, so one shared trigram ("Brně" and "Kubernetes") is not a
    match. Results far below the best match (under a fifth of its score) are
    dropped as noise.
    """
    live = "TRUE" if include_decayed else LIVE
    return f"""
WITH qs AS (SELECT i AS qi, $queries[i] AS qt FROM range(1, len($queries) + 1) t(i)),
qw AS (SELECT qi, unnest(regexp_split_to_array(lower(strip_accents(qt)), '[^a-z0-9]+')) AS w
       FROM qs),
q AS (SELECT DISTINCT qi, x.term AS term, x.field AS field
      FROM (SELECT qi, unnest({_TERMS_OF_W}) AS x FROM qw WHERE length(w) >= 2)),
live AS (SELECT id FROM s.notes WHERE {live}
         AND ($kind IS NULL OR kind = $kind) AND ($source IS NULL OR source = $source)),
lt AS (SELECT * FROM s.note_terms WHERE note_id IN (SELECT id FROM live)),
dl AS (SELECT note_id, field, sum(tf) AS len FROM lt GROUP BY ALL),
stats AS (SELECT field, count(*)::DOUBLE AS n, avg(len) AS avgdl FROM dl GROUP BY field),
df AS (SELECT term, field, count(*)::DOUBLE AS df FROM lt GROUP BY ALL),
scored AS (
  SELECT q.qi, lt.note_id, sum(CASE lt.field WHEN 'w' THEN 1.0 ELSE 0.5 END
    * ln(1 + (stats.n - df.df + 0.5) / (df.df + 0.5))
    * lt.tf * 2.2 / (lt.tf + 1.2 * (0.25 + 0.75 * dl.len / stats.avgdl))) AS score
  FROM q JOIN lt ON lt.term = q.term AND lt.field = q.field
  JOIN df ON df.term = q.term AND df.field = q.field
  JOIN dl ON dl.note_id = lt.note_id AND dl.field = lt.field
  JOIN stats ON stats.field = lt.field
  GROUP BY q.qi, lt.note_id),
qt AS (SELECT qi, count(*) FILTER (WHERE field = 't') AS grams FROM q GROUP BY qi),
cover AS (SELECT q.qi, lt.note_id, count(DISTINCT q.term) FILTER (WHERE q.field = 'w') AS words,
                 count(DISTINCT q.term) FILTER (WHERE q.field = 't') AS grams
          FROM q JOIN lt ON lt.term = q.term AND lt.field = q.field GROUP BY ALL),
ranked AS (SELECT scored.note_id, scored.score,
           row_number() OVER (PARTITION BY scored.qi ORDER BY scored.score DESC) AS r
           FROM scored JOIN cover USING (qi, note_id) JOIN qt USING (qi)
           WHERE cover.words > 0 OR cover.grams >= 0.4 * qt.grams),
fused AS (SELECT note_id, sum(1.0 / (60 + r)) AS fused, max(score) AS best
          FROM ranked GROUP BY note_id)
SELECT {", ".join("n." + c.strip() for c in NOTE_COLUMNS.split(","))}, round(fused.best, 3) AS score
FROM fused JOIN s.notes n ON n.id = fused.note_id
WHERE fused.best >= 0.2 * (SELECT max(best) FROM fused)
ORDER BY fused.fused DESC, fused.best DESC LIMIT $limit::INTEGER
"""
