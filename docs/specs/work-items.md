# Work items

Tasks and managed agent conversations are shown and controlled as one model,
the work item. It is a read model (`cognis/core/work_items.py`) computed from
`tasks` and `managed_conversation_links` on every read. It has no table. Each
item keeps its owner: the task queue or the managed conversation service, and
every action calls that owner's existing route.

## Work links on tasks

Tasks store where their work started (`origin`) and the external item it is
about (`external`). Managed conversation links store `external`; their origin
is the controller conversation they already record.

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
managed conversation keeps its external item.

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
  "waiting": {"kind": "question | gate | approval | credential", "prompt": "…", "options": ["…"], "since": "…"},
  "step": {"name": "…", "index": 2, "count": 3},
  "last_result": {"summary": "…", "deliverable_id": "…", "at": "…"},
  "failure": {"reason": "…", "at": "…"},
  "open_url": "/tasks/<id> | /chat/<conversation>",
  "started_at": "…", "updated_at": "…",
  "actions": ["answer", "approve", "deny", "retry", "cancel", "open", "send"]
}
```

`origin.label` is the origin's title when the caller owns the origin, else
null. `step.index` is 1-based.

### State mapping

| State | Task | Managed conversation |
| --- | --- | --- |
| queued | queued, ready | turn queued |
| waiting_for_you | running or paused with `pending_pause_type` gate, step_input, agent_question, credential_request or auth_challenge, or a pending escalation for the task | open, with a pending question (step or agent) or escalation raised in one of its sessions |
| running | running | turn running |
| paused | paused without a person-facing pause (owner pause, blocked recovery) | turn waiting_controller (a channel waiting for its orchestrator) |
| done | completed | conversation completed or closed; or open and its turn completed or idle ("done, can continue") |
| failed | failed; `failure.reason` from `result_data.failure_reason`, `error` or the summary | open with turn failed or interrupted; `failure.reason` = `last_error` |
| cancelled | cancelled | closed with turn interrupted, or closed/interrupted with `cancelled_by_user` |

A `draft` task (created, never started) is not work and maps to no state. The
list, `list_work_items` and `GET /api/v1/work-items/{id}` leave it out, so no
surface that reads the work items shows it. It stays on the Tasks board; once it
starts, it is `queued`.

Waiting kinds: gate → `gate`; step_input, step_question, agent_question →
`question`; escalation → `approval`; credential_request, auth_challenge →
`credential`.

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
| send | always (tasks); conversation open | task control chat | `agent_conversation_send` |
| open | always | `open_url` | `open_url` |

`send` and `open` are client navigation; they have no work-items endpoint.

## API

- `GET /api/v1/work-items` — query: `project_id`, `origin_type`, `origin_id`,
  `origin_anchor`, `external_key`, `state` (repeatable: an item in any of the states), `agent_id`, `cursor`, `limit`
  (1–200, default 50). Returns `{items, next_cursor, revision}`, newest
  `updated_at` first. Origin type other than `chat`, or an anchor, selects
  tasks only. `revision` is the caller's Work revision read before the page.
- `GET /api/v1/work-items/{id}` — one item.
- `POST /api/v1/work-items/{id}/{answer|approve|deny|retry|cancel}` — body
  `{answers?, mode?, option?, note?, instruction?}`; returns the updated item.
  An action the item does not offer returns 409 `action_not_available`.
  Errors of the owning route pass through unchanged.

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
