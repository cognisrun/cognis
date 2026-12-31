# Work items

Tasks and managed agent conversations are shown and controlled as one model,
the work item. It is a read model (`cognis/core/work_items.py`) computed from
`tasks` and `managed_conversation_links` on every read. It has no table. Each
item keeps its owner: the task queue or the managed conversation service, and
every action calls that owner's existing route.

## Work links on tasks

Tasks store where their work started (`origin`) and the external item it is
about (`external`). Managed conversation links store `external`; their origin
is the controller conversation they already record, except for work a person
started from a document (below).

```json
"origin":   {"type": "app | document | chat | schedule | task | api", "id": "…", "anchor": "…"},
"external": {"system": "github", "key": "github:org/repo#861", "url": "https://…", "title": "…"}
```

`anchor` is an optional place inside the origin document: a comment thread ID
(`fbt_…`) or an action anchor, `action:<name>` or `action:<name>:<key>`.

The server stamps `origin` from the creating execution. A caller can never set
it: the REST create model and the `create_task` tool have no origin field.

| Creation path | Origin |
| --- | --- |
| Rich document action run | `document` (document lineage ID); `app` (setup configuration ID) when an installed app owns the document; `anchor` = `action:<name>`, or `action:<name>:<key>` when the document runs the action from an `ItemRow`, a table row or a checklist item (the key is the admitted value of the input the document maps the row key, or the checklist `id`, to) |
| Work started from delegated feedback | `document` (source lineage ID), `anchor` = the instruction's comment thread |
| `create_task` / composed workflow in a chat turn admitted with document feedback (a Rich follow-up) | `document` (source lineage ID), `anchor` = the follow-up's comment thread |
| Schedule fire | `schedule` (schedule ID); `app` (configuration ID) when an installed app owns the schedule |
| `create_task` / composed workflow in a task step | `task` (parent task ID) |
| `create_task` / composed workflow in any other chat turn, and work a turn delegates | `chat` (conversation ID), no anchor. Rows stamped earlier carry `turn:<turn_id>`; nothing reads it. |
| `/task`, hook tasks | `chat` (conversation ID) |
| `POST /api/v1/tasks` | `api` |

Clones and reruns keep the source task's origin and external item. A fork of a
managed conversation keeps its external item and origin.

## Work started from a document (work board)

A conversation verb on a work board row starts a managed conversation through
`ManagedWork.start_from_board` (`cognis/core/managed_conversations.py`,
`app.state.managed_work`). Its link records `origin` (`app` or `document`, with
the row anchor `work:<verb>:<key>`) in `origin_type`, `origin_id` and
`origin_anchor`; links without them are chat-controlled as before.

- The controller of record is the owner's own document chat on the board
  (`DocumentChat.owner_conversation`), so usage places the work under it. The
  link has no controller session.
- Only the document's owner starts it, in the document's own project (409
  `project_mismatch` otherwise), with an active non-system agent they may use
  there (422 otherwise).
- The target is a new `agent_work` conversation in the document's project with
  the chosen agent under its normal profile; the first turn is the brief, as
  the owner's message (`source: work_board`). When the brief is not admitted,
  the start is undone (link closed, conversation deleted) and the error
  returns to the caller.
- A settled turn leaves the link `completed`, which for this work means idle: the
  owner may send the next message, also after a failed turn. Only `closed` ends
  it, and nothing reopens a closed one. `conversation_run_usable`
  (`cognis/models/task.py`) is the one rule, for the item's actions, sends, the
  finish hook, "Start a new one" and the usable run of a row and verb (the
  newest one). Chat-controlled links keep their own rules.
- The server refuses direct messages to the conversation, also from its owner.
  Its detail names the item (`managed_agent.work_item_id`), and every chat
  surface that shows the conversation sends through that item.
- Every turn (brief, send, retry, also through the managed conversation
  routes) is admitted by `ManagedWork.submit`: the durable request and the
  link's turn commit in one transaction that rechecks the link is usable and
  idle, and nothing is queued, so concurrent sends or a send racing a close
  admit at most one turn.
- Work a person starts with a button reports into no chat: settlement creates no
  completion follow-up (also after a cancel or a lost background wait). Work the
  owner's document chat starts (`document_work`) is marked on its link
  (`control_metadata.started_by` = `chat`), and the end of each of its turns, also one
  the owner's button started, gives that chat one follow-up turn. That turn can
  only read and never joins another turn. It reads the latest result: when the
  owner has already sent the work a new message, the chat sees it running and
  hears the next end. For both, a question the agent asks
  becomes the owner's step question and approvals the owner's escalations,
  both in the target conversation. Results reach the board through work items.
- While a link with the same owner, origin and anchor is open and its
  conversation not deleted, a start returns it instead (PostgreSQL advisory
  lock, SQLite write lock, around the check and the insert).
- The owner writes with `POST /api/v1/work-items/{id}/send` while the agent is
  idle; retry and cancel are the usual actions.

Migration `228_managed_link_origin` and `_ensure_managed_link_origin_columns`
add the nullable columns and `ix_managed_conversation_links_owner_origin`.

`external` is accepted by `POST /api/v1/tasks`, `create_task` and
`agent_conversation_create`. `GET /api/v1/tasks` and `list_tasks` filter by
`origin_type`, `origin_id`, `origin_anchor` and `external_key`.

Existing rows have no origin or external item. Migration
`224_work_item_links` and the bootstrap helper `_ensure_work_item_link_columns`
add the nullable columns and the owner-scoped indexes.

## WorkItem

```json
{
  "id": "task:<task_id> | conv:<link_id>",
  "kind": "task | conversation",
  "title": "…", "agent_id": "…", "project_id": "…",
  "origin": {"type": "…", "id": "…", "label": "…", "anchor": "…"},
  "external": {"system": "…", "key": "…", "url": "…", "title": "…"},
  "state": "queued | running | waiting_for_you | paused | done | failed | cancelled",
  "waiting": {"kind": "question | gate | approval | credential | watch", "prompt": "…", "options": ["…"], "since": "…",
              "key": "…", "generation": 1, "deadline": "…"},
  "step": {"name": "…", "index": 2, "count": 3},
  "last_result": {"summary": "…", "deliverable_id": "…", "at": "…"},
  "failure": {"reason": "…", "at": "…"},
  "open_url": "/tasks/<id> | /chat/<conversation>",
  "action_run": {"document_id": "…", "action": "…", "run_id": "…"},
  "started_at": "…", "updated_at": "…",
  "actions": ["answer", "approve", "deny", "retry", "cancel", "open", "send"],
  "stages": [{"id": "…", "label": "…", "kind": "agent | gate | watch | communication | action",
              "state": "pending | running | waiting | done | failed | skipped | cancelled",
              "owner": {"kind": "agent | person | other", "id": "…"},
              "started_at": "…", "finished_at": "…",
              "evidence": [{"label": "…", "url": "…", "artifact_id": "…"}]}],
  "authorization": {"stages": ["…"], "by": "…", "at": "…", "pipeline": "…", "text": "…"},
  "cost_usd": 0.42
}
```

`authorization` is what the person allowed when board work started
(`core/work_authorization.py`, work-board-v2 §4 and §9): a gate of a listed stage
passes as pre-authorized and its draft goes out as written. `cost_usd` is the
owner's estimate from `core/work_cost.py`: null when any finished Usage attempt
is unpriced, partially priced or not valued yet, never 0 for unknown usage.
Board work over its agent's `max_parallel` stays `queued` until a slot frees
(`core/work_slots.py`).

`stages` is a task's pipeline, projected on read from the stage metadata of its
effective workflow definition and its step runs (no table; empty without stage
metadata). The step-run → stage-state mapping and the owner rule are in
`cognis/core/work_stages.py` and [`work-board-v2.md`](work-board-v2.md) §7;
`evidence` is the owner's only.

`origin.label` is the origin's title when the caller owns the origin, else
null. `step.index` is 1-based. A managed conversation also carries `todos`
(`[{content, status}]`, its agent's current todo list) for its owner; other
readers get an empty list.

### State mapping

| State | Task | Managed conversation |
| --- | --- | --- |
| queued | queued, ready | turn queued |
| waiting_for_you | running or paused with `pending_pause_type` gate, step_input, credential_request or auth_challenge, or a pending escalation for the task | open, with a pending step question or escalation raised in one of its sessions |
| running | running | turn running, or `background`: no turn runs but background commands the agent started still do, and their results resume it |
| paused | paused without a person-facing pause (owner pause, blocked recovery, a `watch` on a `wait` step, an `agent_question` its agent answers) | turn waiting_controller (a channel waiting for its orchestrator) |
| done | completed | conversation completed or closed; or open and its turn completed or idle ("done, can continue") |
| failed | failed; `failure.reason` from `result_data.failure_reason`, `error` or the summary | open with turn failed or interrupted; `failure.reason` = `last_error` |
| cancelled | cancelled | closed with turn interrupted, or closed/interrupted with `cancelled_by_user` |

A `draft` task (created, never started) is not work and maps to no state. The
list, `list_work_items` and `GET /api/v1/work-items/{id}` leave it out, so no
surface that reads the work items shows it. It stays on the Tasks board; once it
starts, it is `queued`.

Waiting kinds: gate → `gate`; step_input, step_question, agent_question →
`question`; escalation → `approval`; credential_request, auth_challenge →
`credential`. An agent question is for the controller agent, so it leaves the
state as the work has it (the turn's state for a conversation); the owner may
still `answer` it. watch → `watch` (state `paused`: it waits on something outside the
workflow, not on a person; `prompt` is the step's `until_text`, and the owner
also gets `key`, `generation` and `deadline`). A managed conversation whose turn is
parked for more than five minutes, for example on a rate limit, stays `running` and
also has `watch`: `prompt` says why and until when, `deadline` is the resume time.

### Recent failures

The list (REST and `list_work_items`) holds a `failed` item only while it is a
recent failure. A task shows when it failed within 24 h by `completed_at`
(never `updated_at`, which later bookkeeping bumps) and no later run replaced
it: a successful run of the same schedule (`scheduler` source) or the same
origin (type, ID and anchor), or a rerun started after it. A managed
conversation shows while its `completed_at`, else its last change, is within
24 h, unless the user cancelled it. Task rows are never changed; a failed task
that no longer shows stays failed on the Tasks board and opens by ID.

### Actions

Only the owner of the task or conversation gets actions other than `open`.

| Action | Offered when | Task owner | Conversation owner |
| --- | --- | --- | --- |
| answer | waiting kind question, with a pending step question or agent question | step question: `POST /tasks/{id}/step-response`; agent question: `answer_question` | step question: notification resolve; agent question: `answer_question` on the owner's behalf (not for channels) |
| approve / deny | waiting kind gate or approval | pending escalation: escalation resolve; else gate-response with an offered gate action (default `continue` / `cancel`, or `option`) | escalation resolve (not for channels) |
| retry | task failed; conversation turn failed or interrupted | `POST /tasks/{id}/retry` (optional `instruction`) | managed retry (not for channels) |
| cancel | task queued, ready, running, paused; conversation open | `POST /tasks/{id}/cancel` | managed close (interrupts, then closes) |
| send | task running a `run` step with `allow_questions` (a waiting step question also takes it) | the message is queued for that step as a `context_only` comment, which its conversation takes at the next turn boundary; a waiting step question is answered with it | conversation open, started from a document, and its agent idle: `POST /work-items/{id}/send` |
| open | always | `open_url` | `open_url` |

`open` is client navigation; it has no work-items endpoint.

## API

- `GET /api/v1/work-items` — query: `project_id`, `origin_type`, `origin_id`,
  `origin_anchor`, `external_key` (repeatable, at most 100: an item about any of
  the keys), `state` (repeatable: an item in any of the states), `agent_id`,
  `include_history`, `cursor`, `limit`
  (1–200, default 50). Returns `{items, next_cursor, revision}`, newest
  `updated_at` first. A link's origin is its document or app when a person
  started it there, else its controller chat; origin types `schedule`, `task`
  and `api` select tasks only. `include_history=true` also lists failures that
  are no longer recent (a row's run history); the default list is unchanged.
  `revision` is the caller's Work revision read before the page.
- `GET /api/v1/work-items/{id}` — one item.
- `POST /api/v1/work-items/{id}/{answer|approve|deny|retry|cancel}` — body
  `{answers?, mode?, option?, note?, instruction?}`; returns the updated item.
  An action the item does not offer returns 409 `action_not_available`.
  Errors of the owning route pass through unchanged.
- `POST /api/v1/work-items/{id}/send` — body `{text, idempotency_key?}` (text
  1–8000 chars); returns `202` with the item. A conversation starts a turn with
  the owner's message, once per
  `idempotency_key` and text: a repeat returns the item and starts nothing. A task
  ignores the key and delivers the message to its active step (see Actions). 404
  when the caller cannot see the item, 403 for another member of its project, 409 for a task in any
  other state (`not_steerable`: gate, watch, deterministic step, not running), a
  chat-controlled link (`chat_controlled`), a closed one (`closed`) or one whose
  agent is still working (`active_turn_running`).
- `POST /api/v1/work-items/{id}/resume` — body `{key, generation, outcome:
  "met" | "failed", evidence?: [{label, url | artifact_id}]}`; the owner ends a
  task's wait ([`14-workflow-engine.md`](14-workflow-engine.md) "Wait steps").
  Returns the item; a repeat of the recorded outcome is a no-op. 403 for another
  member, 409 `stale_wait` or `wait_already_resolved`.

## Starting work from a row

An item list (`data_table` with `layout: "items"`) may declare `item.work`:
up to 8 verbs (`{id, label, mode: "conversation" | "task", workflow?, when?}`;
a task verb names its workflow), up to 4 allowed `agents` (the first is the
default), the row `context` columns (`key_column` defaulting to the block's
`row_key`, `system_column`, `url_column`, `title_column`,
`description_column`, `notes_column` for the private notes, up to 8 `fields`) and an optional `on_finish` naming a
declared workflow action. Publishing checks the columns against the declared
columns like the other item slots. The block carries an `id`, which callers
name as `block_id`.

`POST /api/v1/deliverables/{id}/work` with `{block_id, key, verb,
idempotency_key, text?, agent_id?, params?}` starts work on one row. Only the
document owner may call it (403 for other readers), on the lineage or its head
revision (an older revision answers 409 `refresh_required`). A replayed
`idempotency_key` returns the work it named before anything is evaluated
again: the task it created, or the work it found in progress, to which the key
is bound in `rich_work_starts` (also after that work finished). Conversation
starts are bound the same way.
A page-level list whose query condition hides it offers no rows. Keys with
control characters or over 512 characters are refused (409 `row_incomplete`).
The server evaluates the
block's rows for the owner as `GET .../data` does (fresh rows only, `params`
are the document params) and picks the row whose `row_key` equals `key`;
nothing about the row is read from the request. 404 for an unknown block,
verb or row, 409 when the verb's `when` is false for the row, 422 for an
agent outside `agents` or not usable by the owner in the document's project.

The work gets origin `{type: "app", id: <configuration>}` for a package
document, else `{type: "document", id: <lineage>}` (the rule action runs use),
anchor `work:<verb>:<key>`, and the external item `{system, key, url, title}`
from the row (only `http(s)` links). The brief is a fixed server template:
verb label and title, item, link, the description quoted line by line (at most
2000 chars), the declared fields on one line each value flattened, and the
owner's text. Undeclared columns never reach it.

A task verb submits a task in the normal queue (`source_type
"deliverable_work"`, the agent, the verb's workflow, the document's project,
`vars` `{brief, verb, key, text}`, in-app notifications). A conversation verb
starts a board-controlled managed conversation (see "Work started from a
document"), whose open link for the same row is returned the same way. Under a
per-owner, origin and anchor lock
(`pg_advisory_xact_lock` on PostgreSQL), a start while non-terminal work with
the same owner, origin and anchor exists returns that item with
`created: false` (200); a new start returns 201 `created: true`. The same
`idempotency_key` returns the same work.

### Finish hook

Each result of work started from a row runs the list's `on_finish` action
once (`cognis/core/work_finish_hooks.py`). A result is a terminal task status,
a terminal turn of a board conversation (once the link settled it or a later
turn was admitted; a turn that handed over to its automatic continuation is
not one), or the conversation's close. The action is resolved from the
document's current head by the verb in the anchor: it runs only when every
list declaring that verb names the same `on_finish`. It runs as the document
owner through the normal action admission (never joining another result's
run), with idempotency key
`finish:<work_id>:<task status>:<attempt> | <turn_id> | closed` and the inputs the action
declares out of `{work_id, kind, key, verb, agent_id, state, result_summary,
deliverable_id, finished_at, cost_usd}` (`state` is `done`, `failed` or `cancelled`;
`result_summary` at most 4000 chars and the declared length; `cost_usd` is the
estimate of `core/work_cost.py` when the action runs, omitted while any of the
work's usage is unpriced or not valued yet, work-board-v2 §9). The action run's
ID derives from that key, so every pass, trigger and replica finds or joins the
same run. An action named as `on_finish` runs only this way (403
`action_not_declared` otherwise).

Each replica runs a pass for an owner after a local commit changes that owner's
work, and `WorkFinishReconciler` (`cognis.core.invariants.work_finish`) runs a
pass over all board work changed in the last 7 days at startup and every 10
minutes. A result older than that window is not recorded. Known limits: a
task result that a retry replaces before any pass saw it is not recorded;
conversation results carry no `deliverable_id`, and lose their summary when
the next turn starts before a pass; renaming the `on_finish` action records
results within the window again under the new action.

The same pass tells the person: a `done` or `failed` result (never a close) of work
they started gets one inbox entry and its push, whether or not the list declares
`on_finish`. Its ID derives from the result's key, so replicas and repeated passes
announce it once (a retried task that ends again is announced again); a result older
than a day, or recorded before it could be announced, is not. It says the verb and outcome, the item's title and the agent, never
a summary or message, and opens the document on its last list of finished work
(`item.run`), with the work in that list's `detail.param` when it has one. It
replaces the in-app notification a task would send by itself. Work a workflow starts
(`work_start`) stays silent; a conversation's results are announced from the person's
first message to it on (`control_metadata.started_by` = `task:<id>`). Work the
document's chat starts for the owner is announced like their own, besides reporting
to that chat.

A document without a `chat` declaration still gets
its owner's controller chat for board conversations: the producer agent with
the default profile and no actions.

## Tool

`list_work_items` takes the same filters and returns the same page without
`revision`. It is read-only and available wherever task status reads are.

## Live updates

There is no new channel. Every committed change to a task, managed conversation
link or notification bumps the owner's Work revision
(`cognis/store/work_live_invalidation.py`), and the controller sends the
existing WebSocket frame to the owner's connections on every replica:

```json
{"type": "work_invalidated", "reason": "work_invalidated", "revision": 42, "work_scope_key": "*"}
```

A client refetches when `revision` is higher than the one its list was read at.

## Access

Without `project_id` the list holds the caller's own tasks and managed
conversations. With `project_id`, a member with view access also sees
project-visible tasks of other members; non-members see only their own work in
that project. Reading one item uses the task read rule (`can_read_task`) or
link ownership; a deleted agent conversation is not an item. Pending questions
and escalations join only when they are addressed to the caller, and a reader
who does not own the task sees the waiting kind without its prompt or options. A missing item and one the caller cannot see return the same
404 `Work item not found`. Action routes re-check ownership in the owning
route.
