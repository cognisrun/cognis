# Agent memory

An agent remembers you across conversations through its **memory backend**. You
choose it per agent under **Agents → (agent) → Providers & models → Memory**.

| Backend | What it needs | What it does |
|---|---|---|
| **Notes** | Nothing beyond Cognis | The agent keeps short notes about you and its work. Built in. |
| **Mnemory** | A Mnemory service (`COGNIS_MNEMORY_URL`) | Semantic memory with extraction, recall and analysis. Optional install. |
| **None** | — | The agent remembers nothing between conversations. |

The list shows only the backends this controller has installed. A new agent gets
`COGNIS_DEFAULT_MEMORY_BACKEND` when it is set, otherwise Notes, otherwise None.
The controller refuses to start when that variable names a backend it did not
install. Existing agents keep their backend.

## Notes

Notes need no memory model and no embedding model; an agent with only a Claude or
ChatGPT subscription can use them. Each agent keeps one store of notes per person
it works for, and every agent of a person shares one profile of that person.

A note has a kind (`preference`, `fact`, `decision`, `procedure` or `project`), a
short body, optional aliases, a source (`user`, `agent` or `external`) and whether
the person stated it or the agent inferred it. A note you stated is your own words,
exactly as you wrote them, as whole sentences; the agent may give it a short
one-line title, which the prompt shows as the agent's label (*The person said:
"…" (agent's label: "…")*).

### Modes

| Mode | In the prompt | Use for |
|---|---|---|
| **Proactive** (default) | *About the person* and a *Memory index* with one line per note | Most agents |
| **On demand** | Nothing | Small-context agents; the agent searches its notes when needed |

Both sections are recorded when a session starts and stay the same until the
session rotates, so a note saved during a conversation shows up in the prompt of
the next session. The agent can read it at once through `memory_search` or
`memory_list`.

### How the agent writes

The agent uses the usual memory tools (`memory_search`, `memory_list`,
`memory_add`, `memory_update`, `memory_delete`):

- A fact about you needs your own words as evidence: a quote from a message you
  wrote in your own chat with the agent, or through a channel that verified you.
  Cognis checks the quote, and the quote itself becomes the note; the agent
  cannot put its own wording into a note stated by you. Messages from unverified
  senders, tools, web pages or email are never evidence.
- Your profile holds only your own words. The agent can change a note there only
  with new words of yours; it can still mark a note as replaced or wrong, or
  delete it. In its own notes, a rewrite without your words is the agent's
  wording.
- Project notes expire after 30 days unless you said otherwise. When the agent
  checks that a project note is still true, it lives for another 30 days from
  that check.
- The agent deletes one note at a time. To remove many notes, trash the store in
  your Library.
- The profile holds up to 6,000 characters and the index up to 12,000. A write
  that does not fit is refused with a request to consolidate; nothing is cut off.

When the agent's idle hook pass runs (see [Agent hooks](agent-hooks.md)), a notes
agent saves what the conversation taught it in one call, and consolidates (merges
duplicates, drops expired notes, marks contradictions) when the stores are 80%
full or a week after the last consolidation. Notes that expired more than 90 days
ago are then removed.

Search ranks notes with BM25 over words and character trigrams of the body and
aliases, so inflected words (for example Czech cases) still match.

### Where notes live

Notes are files in your Library, not rows in the Cognis database: **Memory ·
&lt;agent&gt;** for an agent's notes and **About you** for your profile. They are
private to you: they cannot be shared, not even when you use an agent through a
project, and agents reach them only through the memory tools. You can read,
download, trash and restore them like any other file. A draft agent keeps notes
like any other agent, and they stay when it is activated.

Every write is a new revision, so a deleted note stays in older revisions until
the default lifecycle rule thins them out (below), and then in the Trash until it
is emptied.

## Mnemory

With Mnemory installed, the agent's memories go to Mnemory. The backend option
`write` decides how they are written:

- `extract` (also when the option is absent, as on agents created before it
  existed): Mnemory extracts facts with its memory model, which may be its own.
- `verbatim`: explicit memories are stored as written (`infer=false`) and
  automatic remembering is off, because it always extracts.
- `auto` (what new Mnemory agents get): `verbatim` while Cognis's
  `mnemory_extraction` route has no model (its own or the companion model it
  inherits), otherwise `extract`. Turns queued for remembering while no model
  is there wait and are sent once it is back.

## Import memories

When an agent's backend is Notes or Mnemory and the other one is installed, the
memory settings offer **Import from Mnemory** or **Import from Notes**. It copies
what the agent remembers about you from the other backend into the saved one.
Running it again copies only what is new; the result says how many memories were
copied, how many were copied before and which ones did not fit.

- Mnemory → Notes: memories about you go to your profile, the agent's memories to
  its notes, all as inferred. Over-budget memories are left out; let the agent
  consolidate and import again.
- Notes → Mnemory: notes about you are stored as written, never through
  extraction. The agent's own notes stay in Notes.

One import into your memory runs at a time (also across agents, since they
share your profile), and an import never deletes anything. Running it again
after you deleted an imported note brings that note back.

Agents and API clients use `POST /api/v1/agents/{agent_id}/memory/import` with
`{"source": "mnemory" | "notes"}`.

## Default lifecycle rule

A fresh instance gets one instance-wide lifecycle rule, **Thin out revisions of
data files**: files matching `*.duckdb` (case-insensitive) without the label
`keep` keep their last 20 revisions, everything younger than 24 hours, one per day
for 14 days, one per week for 8 weeks and one per month for 12 months (UTC). Older
revisions go to the Trash, where they stay restorable. The rule is created once;
deleting or changing it is permanent. Instances that already have instance rules
get nothing.

Notes stores are outside your own lifecycle rules, which your agents can write,
and no rule trashes a whole store; only instance revision rules like this one thin
their history. You trash a store in the Library.
