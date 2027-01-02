# Memory backends

User guide: [Agent memory](../guide/memory.md).

## Installed backends and resolution

Memory backends are registered in `cognis/providers/backends/memory/` with
`register_backend(kind="memory", ...)`. Each descriptor declares `installed(deps)`;
`build_memory_backends` (`cognis/providers/memory/backends.py`) validates
`COGNIS_DEFAULT_MEMORY_BACKEND` against the installed IDs before it constructs any
client, then builds one provider per installed backend. The application owns the
resulting `MemoryBackends` and closes every client on exit.

- `mnemory` is installed only when `COGNIS_MNEMORY_URL` is set. Without it the
  controller creates no Mnemory client at all (turns, routes, health, shutdown).
- `notes` is installed when the artifact store exists, which is always in a
  running controller.
- `none` is always available.

Every runtime path resolves the agent's own backend from
`capabilities.memory_backend`: turn context, memory tools, the remember queue,
bootstrap and hooks. An agent whose backend is not installed gets no memory and no
memory tools. The effective tool inventory (preview and runtime) passes the
application's installed set through `select_static_tools(memory_installed=...)`,
so both agree. Diagnostics report memory readiness per installed backend.

New agents get `COGNIS_DEFAULT_MEMORY_BACKEND`, otherwise `notes`, otherwise
`none`; stored agents are never changed.

## Provider protocol

`MemoryProvider` (`cognis/providers/base.py`) lists what the runtime calls:
session identity (core memories), recall, remember of evidence and user events,
the `memory_*` tool handlers, and artifact operations. A backend declines an
optional capability explicitly instead of returning an empty result. A backend
that owns its tool schemas (`notes`) supplies them through its descriptor's
`tools`; the router then dispatches the same `memory_*` names to that backend
(`memory_backend_owns_tools`).

`MemoryRuntimePolicy` carries, besides the mode flags, `session_bound` (Mnemory
memories are keyed to the Intaris session; notes are not) and `write_mode`.

## Notes backend

### Storage

Notes are controller-owned records in DuckDB files stored as Cognis artifacts; no
memory content enters Cognis DB tables. There are two stores:

| Store | Key | Purpose constant | Library title |
|---|---|---|---|
| Agent notes | (agent, person) | `MEMORY_AGENT_STORE_PURPOSE` (`memory_notes`) | Memory · &lt;agent display name&gt; |
| Person profile | person, shared by all their agents | `MEMORY_PROFILE_STORE_PURPOSE` (`memory_profile`) | About you |

Both stores belong to the person, in no project, the agent store with
`owner_agent_id` set to the agent. The purposes are reserved
(`RESERVED_ARTIFACT_PURPOSES`): only the backend writes them, with its own
authority (`ContentActor.memory_store`, keyed by agent and person) that is separate
from the caller's right to use the agent in the conversation, so people who use a
project agent each get their own private store. Generic artifact reads and writes,
`data_sql` and grants refuse memory stores for every agent actor; they cannot be
shared or published. Agents reach them only through the memory tools, and the
person keeps them in the Library (read, download, trash and restore).

The backend owns the schema (`notes/sql.py`, `SCHEMA_VERSION`); prompts and tools
never name files or physical storage, so the store can later move (for example to
DuckLake) without changing them. Each write goes through `controller_sql` with
`save_as` and produces a new artifact revision. The first write creates the store
under a row lock of the owning agent or user, so concurrent first writes create one
store; later concurrent writes are serialized by the artifact revision check and a
loser gets `memory_store_busy`.

A note has `kind` (preference, fact, decision, procedure, project), `body`,
`title`, `aliases`, `source` (user, agent, external), `stated`, `evidence`,
`evidence_event`, `written`, `verified`, `expires`, `origin_ref` and
`superseded_by`. Live notes are those not superseded and not expired. `origin_ref`
is unique per store: an insert whose origin is already there (superseded or not)
is skipped inside the write. Vectors are deferred; the store has no vector table.

### Prompt sections

In proactive mode the controller renders two sections, *About the person* (profile
notes) and *Memory index* (one line per agent note: the title, or the body cut to
100 characters), as the session's core memories. About the person shows a stated
note as the person's words, `- The person said: "<body>"`, followed by
`(agent's label: "<title>")` when the agent gave one; an inferred note shows as
`- (inferred) <body>`. Every Memory index line says whose words it shows, with
the text quoted: `- <id> (<kind>) the person said: "<body>"` for a stated note,
`agent's label: "<title>"` when the note has a title, `(inferred) "<body>"` for
the agent's own note, so the agent's words in quotes never look like the
person's. Every rendered note is one line: runs of whitespace, line breaks
included, become one space, and quoted text escapes its own `"` and `\` so it
cannot close its quotes. Storage keeps the text verbatim. The budget counts at
most the characters of these rendered lines. They follow the recorded-prefix rule: recorded
when the session is first assembled and rendered from that record until the
session rotates; live content is never re-rendered into the prefix. On-demand mode
renders nothing.

### Budgets and write rules

The profile is limited to 6,000 characters and the index to 12,000. A write that
would exceed a budget is refused with a request to consolidate; nothing is
truncated. Tool-level rules (`notes/tools.py`):

- `source` and `stated` are set by the controller, never taken from tool
  arguments. A note is stated by the person (`source=user`, `stated=true`) only
  when its `evidence` quote (at least 8 characters, at most 600) matches a message
  that the controller marked as written by the memory subject
  (`subject_authored_by` on the Intaris user event). The turn scheduler and the
  agent loop set that mark only for messages admitted with an authenticated
  origin: the person in their own app chat or a verified channel sender. Messages
  of unverified senders (which run as the owner), workflow and fork instructions
  and other people's messages carry no mark. The quote is stored as the person
  wrote it, widened to the whole sentence the quote is in (sentences end at
  `.`, `!` or `?` before a space, or at a line break), so a quote cannot drop
  words around it such as a negation; a sentence longer than 600 characters is
  refused. It is stored with the event reference (`<session>:<seq>`) in
  `evidence_event`.
  A stated note's body is that quote: a note gives either `evidence` (the
  person's words, which become the body) or `body` (the agent's wording), never
  both, so no check of whether some other text follows from a quote is needed.
  With evidence the agent may add a one-line `title` of up to 80 characters
  (control characters, line breaks and tabs included, and U+2028/U+2029 are
  refused with `memory_invalid_arguments`), which is always shown as the
  agent's label. A note about the person needs such
  evidence; other notes without it are the agent's (`source=agent`). An idle
  fork copies the source session's events, so copied messages keep their mark;
  the fork's own instruction has none.
- `memory_update` replaces the text with new evidence (stated again) or with a
  body, which is the agent's wording and resets `source`, `stated`, the evidence
  and the title. The profile store refuses a body without evidence
  (`memory_evidence_not_found`, as on add); superseding, contradicting and
  deleting profile notes still work.
- `memory_verify` confirms a note is still true: it sets `verified` and moves a
  project note's expiry to 30 days from that check, so a project note lives as
  long as someone keeps confirming it.
- `project` notes expire after 30 days on the kind the write results in (also
  when an update changes the kind); a longer `expires_days` needs stated
  evidence.
- A `memory_add` batch writes one store; a batch with notes for both is refused
  (`memory_mixed_stores`) before anything is written.
- `memory_delete` removes one note and its history rows. Agents have no bulk
  delete; the person removes a whole store in the Library.
- Bodies are limited to 600 characters, batches to 20 notes, queries to 200 and
  aliases to 60 characters (schema `maxLength`, validated before the tool runs;
  this bounds each text to four times as many UTF-8 bytes).

### Search

`memory_search` accepts several queries and ranks live notes with BM25 computed in
SQL over accent-stripped words and character trigrams of body and aliases, so
inflected forms match. Trigrams are generated only for words of 3 to 32
characters; longer tokens match as whole words. No DuckDB extension is needed,
which keeps the image offline-capable.

The SQL worker returns at most about 24 KB per result and marks a cut result as
`truncated`. Reads that must be complete (sections, consolidation, import) fail
with `memory_result_too_large` on a truncated result or read in pages of one
store revision; only search and list results may be partial.

### Idle pass and consolidation

The bundled memory hook in the combined idle pass gives a notes agent its usage
and a `consolidation_due` flag, and the agent saves what it learned in one
`memory_add` batch. Consolidation (merge, expire, mark contradictions) is due when
a store is 80% full or 7 days after the last consolidation. The consolidation mark
is written when the hook run starts, after its snapshot succeeded; the same write
purges notes that expired more than 90 days ago, with their terms and history.

What stays recoverable: every write is a new artifact revision, so a deleted or
purged note stays in older revisions of the store until the lifecycle rule thins
them out (and then in the Trash until it is emptied). Trashing a store in the
Library removes it for every agent turn at once.

## Mnemory write mode

The Mnemory option `write` is `extract`, `verbatim`, `auto` or absent. Absent
means `extract`, as for every agent before the option existed: Mnemory may have
its own extraction model, which Cognis cannot see. New Mnemory agents get
`auto` (`new_agent_options` of the backend, stored when the agent is created):
the turn decides (`settle_write_mode`), verbatim when Mnemory's own extraction
requests would find no model. `extraction_available` resolves
`routes/mnemory_extraction` for the Mnemory companion exactly as the inference
endpoint does (global routes only, companion-model inheritance, provider status
and model checks) without sending a request. The same decision gates trusted
evidence admission in the turn scheduler. The remember queue drops a queued send
only when the agent's `write` is `verbatim` or the backend or profile vetoes it;
an `auto` item while no extraction model is available goes back to the queue
unsent, without counting an attempt, and is tried again after the longest
backoff, so it is sent once extraction is back.
In verbatim mode explicit memories are stored with
`infer=false`, assistant-role memories are refused (`memory_verbatim_assistant`),
and automatic remembering is off, because turn remembering always extracts. The
turn's choice is recorded in runtime metadata as `memory_write`. An absent option
keeps stored options and the policy fingerprint unchanged.

## Import between backends

`POST /api/v1/agents/{agent_id}/memory/import` with `{"source": "mnemory" |
"notes"}` copies the person's memories with the agent from the source backend into
the agent's saved backend (`cognis/providers/memory/migration.py`). Both must be
installed; otherwise 409 `memory_import_unsupported` or
`memory_backend_unavailable`.

- Mnemory → notes: every active memory, read page by page through Mnemory's
  browse cursor; user-role memories go to the profile, others to the agent store, as inferred notes with
  `origin_ref=mnemory:<id>`. Memories that do not fit are skipped as
  `over_budget`.
- Notes → Mnemory: profile notes are stored as written (`infer=false`, role
  user) with the label `origin=notes:<id>`; notes whose origin Mnemory already
  has are skipped. The agent's own notes stay in Notes and are counted as
  `agent_notes`: Mnemory does not store assistant memories as written, and
  extraction would change them.

Imports into one agent's memory of one person run one at a time under the
coordination lease `memory_import:<agent>:<person>`, and imports of one person
under `memory_import_person:<person>` too, because every agent of the person
writes the same profile (409 `memory_import_running` while another runs). Each
run writes under call IDs of its own (`import:<run>:<store>:<batch>`), so a
later run is never mistaken for the replay of an earlier one. In the notes store
the origin check runs inside the insert, so even two writes of one origin keep
one note. An import never deletes. Repeating an import copies only what has no origin record yet; the
response counts `copied`, `already_copied` and `skipped` by reason.

## Remember-queue dispatch boundary

A queued remember is sent only while the agent's backend and policy still allow
it. After the Intaris reads for an item, the queue locks the agent row (and the
session row the policy depends on) with `FOR UPDATE`, rechecks the policy in that
transaction, marks the item `dispatching` and commits; only then is the item sent.
No lock or transaction is held across the external call. A backend change commits
either before the recheck, and the item is vetoed, or after `dispatching` has
committed. An item committed as `dispatching` before the change may still be sent,
like a call already in flight when a turn is cancelled. SQLite ignores
`FOR UPDATE`; the guarantee holds on PostgreSQL.

## Default lifecycle rule

`ensure_default_instance_rules()` (`cognis/core/content_lifecycle_rule_service.py`)
runs at startup. On an instance without instance rules and without the marker
setting `content.lifecycle_default_rules_seeded`, it creates the active instance
rule *Thin out revisions of data files*: filename glob `*.duckdb`
(case-insensitive) and label `keep` missing; action trash revisions with
keep_last 20, keep everything younger than 24 h, daily for 14, weekly for 8,
monthly for 12, timezone UTC. The marker is written under the instance scope lock
in the same transaction, so the rule is created once and never recreated after a
deletion. Notes stores fall under it.

Memory stores are outside every rule of a person (which their agents can write)
and outside whole-document Trash of instance rules (`RuleSpec.covers` and the
sweep's SQL prefilter): only instance revision rules such as this one thin their
history. The person trashes a store in the Library.

## Quality evaluation

`scripts/eval/longmemeval/` prepares a LongMemEval comparison of notes and Mnemory.
It runs only as a dry run without approval; a real run calls paid models and needs
the maintainer's approval for that run.
