# Work board v2: shared contract

Status: partly built. The table below says what the released package (0.2.x) does
and what is still a plan. Where the code and a section differ, the code wins.
The user guide is [Work board](../guide/work-board.md).

| Part | State |
|---|---|
| Ledger, now at schema version 4 (§1, §14, §15); action kinds (§2); authorization (§4) | Built |
| `wait` step, resume and stages in the platform (§5, §7); `work_start`, queue and cost (§9) | Built |
| Intake input, `proposal` and `work_list` blocks, item framework (§10–§12) | Built |
| Areas, families and presets, pages, updates, recap, notes, agent results (§14–§16) | Built, except the rows below |
| Targets `records`, `notes`, `chat`, `mail`, and the implicit `board` and `source:<id>` (§3) | Built |
| A standalone watch for source statuses, `watch.add` (§6) | Built: the merge settles it |
| Target `journal` (§3) | **Planned.** The setup does not offer it |
| Pipelines in the board (§8) and the watches of their stages (§6) | **Planned.** `pipelines` is only stored, no preset ships one, and `pipeline.start` stays `never` |
| My Day status lines (§13) | **Planned.** `my_day_feed` is only stored |
| Week and Insights pages (§16) | **Planned** |
| A button that sends a note to the source as a comment | **Not built** (an earlier version was removed). A `source.action` can still write there |

The phases V1–V8 name who built or owns a section. They are history, not a
schedule.

Product direction, mockups and rationale live in the Work board v2 design report;
this file holds only what implementers must agree on.

**Generic by design: no domain vocabulary in core; domains are presets (§15).**
The core knows items, links, owners, lanes, families, severity, group keys and
areas. Kinds, statuses, lane mappings, areas, pipeline templates and source
actions of a domain (for example software engineering) ship as setup presets.
No vendor, client, agent or person names in code, fixtures or UI strings either.
Examples in this file marked *engineering preset* are preset content, not core.

## Ownership and order

| § | Section | Owner | Start |
|---|---|---|---|
| 1 | Ledger v3 and migration | V6 | after the 0.1.x fix release and the F3 package bump |
| 2 | Action kinds | V6 (registry), V4 (UI use) | with V6 |
| 3 | Targets | V6 | with V6 |
| 4 | Authorization | V2 (start record), V6 (evaluation) | V2 after F2c and F3 land |
| 5 | Workflow `wait` step and resume | V1 | now |
| 6 | Watch evaluation | V6 | with V6 |
| 7 | Stage metadata and projection | V1 | now |
| 8 | Pipeline declaration | V6 | with V6 |
| 9 | Server-side start, queue, cost | V2 | after F2c and F3 land |
| 10 | Intake input | V5 | now |
| 11 | `proposal` and `work_list` blocks | V4 | now |
| 12 | Item framework and command palette | V3 | after F2c and F3 land |
| 13 | My Day status lines | V8 | after V6 |
| 14 | Areas and filters | V6 0.2.1 (config, columns, neutral default), V7 (pages, filter bar, Today rule, grouped area page, analytics split), V8 (counts per area) | V6 0.2.1 after 0.2.0; V7 with V7 |
| 15 | Families and presets | V6 (0.2.1: families, preset loader, `engineering` and `general` presets, upgrade, contract test) | V6 0.2.1 |

V2 and V3 touch the same files as F2c and F3 (start sheet, mini chat,
`cognis/core/rich_work.py`, the finish payload) and rebase on them. V1, V4 and V5
build against this file and do not depend on each other.

## 1. Ledger v3 (V6)

> The released ledger is version 4: §14 and §15 add areas and families, §16 the
> recap, notes and agent runs.

DuckDB, package-owned, version key `schema_version = "3"`, checked as today
(`cognis/system_skills/work-board/cognis-package.json`).

| Table | Columns | Writers |
|---|---|---|
| `items` | `id` PK, `title`, `kind`, `owner`, `holder`, `holder_kind` (`person`\|`agent`\|`other`), `waiting_on`, `lane`, `priority`, `due_at`, `plan_day`, `plan_rank`, `estimate_min`, `next_action`, `last_said`, `last_said_by`, `last_said_at`, `owner_seen_at`, `person_state`, `person_fingerprint`, `snoozed_until`, `journal_item_id`, `first_seen_at`, `updated_at`, `fingerprint` | sweep: facts; person: plan, state, seen; finish hook: result |
| `links` | `item_id`, `system`, `kind`, `key` UNIQUE, `url`, `title`, `state`, `role` (`origin`\|`record`\|`thread`\|`message`\|`signal`\|`event`\|`document`\|`related`), `first_seen_at`, `last_seen_at` | sweep, apply |
| `promises` | `id` PK, `item_id`, `direction` (`mine`\|`theirs`), `who`, `text`, `due_at`, `link_key`, `state` (`open`\|`kept`\|`broken`\|`dropped`) | sweep, apply |
| `events` | `id` PK, `calendar`, `starts_at`, `ends_at`, `title`, `attendees`, `item_ids` JSON, `prep_state`, `processed_state` | sweep |
| `proposals` | `id` PK, `origin` (`quick_input`\|`meeting`\|`sweep`), `input_ref`, `created_at`, `state` (`open`\|`applied`\|`dismissed`) | interpret, apply |
| `proposal_actions` | `proposal_id`, `n`, `group`, `kind`, `target`, `title`, `params` JSON, `item_id`, `mode` (`auto`\|`ask`), `selected`, `result` (`pending`\|`done`\|`failed`\|`waiting`), `result_ref`, `reason` | interpret, apply, person (`selected`) |
| `waits` | `work_id`, `stage`, `key`, `generation`, `link_key`, `until` JSON, `fail_on` JSON, `opened_at`, `closed_at` | pipeline step on entering `wait`, merge on resume |
| `runs` | as 0.1, plus `cost_usd`, `authorized` JSON | finish hook |
| `stage_events` | `work_id`, `stage`, `kind`, `owner`, `state`, `at`, `evidence` JSON, `authorized` (`pre`\|`approved`) | finish hook |

Rules:

- Column ownership is enforced by `guard.sql` as in 0.1: the sweep never writes
  person columns; the person never writes collected columns.
- Linking: the sweep attaches a new link to an existing item only by a
  deterministic rule (same URL; a link whose `closes` names a linked key, for
  example in the *engineering preset* a PR that closes an issue; same thread
  key). Anything else becomes an `item.link` proposal (§2). Items never merge
  silently. `kind` and `link.kind` are preset vocabulary (§15); `role` is the
  closed core set above.
- **Migration** starts from the latest released 0.1.x ledger (the version on
  main when V6 starts), not from 0.1.0. Every 0.1 row becomes one item plus one
  link with its key. `person_state`, `person_fingerprint`, `snoozed_until`,
  `journal_item_id`, `runs`, `log` and `sweeps` are preserved unchanged. The
  migration is idempotent and is qualified on a synthetic seeded 0.1.x ledger of
  production shape (≥ 50 items, all kinds, person state set) before release;
  the production setup's seeded data must survive the upgrade.

## 2. Action kinds (V6 registry, V4 UI)

Closed, versioned set with one source of truth:
`cognis/core/work_actions.py` (`WORK_ACTION_KINDS_VERSION`, a `StrEnum`, one
Pydantic params model per kind). The TypeScript types in
`ui/src/lib/generated/work-actions.ts` are generated from it by
`scripts/generate_work_action_types.py`; a unit test fails when the generated file
is stale. Never edit the TS file by hand. A change bumps the version and
regenerates in the same commit.

Version 1 (shipped in 0.2.0): `item.create`, `item.update`, `item.link`,
`item.plan`, `pipeline.start`, `promise.add`, `watch.add`, `ticket.create`,
`ticket.update`, `note.write`, `message.draft`, `message.send`,
`journal.capture`.

Version 2 (V6 0.2.1): `ticket.create` and `ticket.update` become
`record.create` and `record.update` (params `record_key` instead of
`ticket_key`; the target type says what a record is: an issue, a case, a CRM
entry); `source.action` is added (§14.3). `LinkRef.role` uses the core roles of
§1. The 0.2.1 upgrade rewrites `ticket.*` in stored `authorize` rules and open
`proposal_actions` rows to `record.*`.

The proposal block (§11) is kind-agnostic; it renders `title`, `group`, `mode`,
`result` and `reason` only.

## 3. Targets (V6)

Setup config `targets[]`: `{id, type, label, agent, skill?, tool?, system?}`,
`type` in `board | records | notes | chat | mail`, planned: `journal` (`tickets` before
0.2.1; the upgrade renames it). `agent` must be in
the setup's allowlist. `board` is implicit. A `journal` target writes only
through Journal's exported actions as an agent Journal already grants write
access; without that grant setup rejects the target.

## 4. Authorization (V2 record, V6 evaluation)

- Setup config `authorize[]: {kind, target?, mode: auto|ask|never}`; the most
  specific match wins; default `ask`.
- A start may carry an authorization line: the stage IDs the person allows
  without asking (§9). It overrides `ask` for those stages only, never `never`.
- `message.send` in the owner's name runs directly only through an explicit
  `auto` rule for that target or a listed stage. Otherwise, and always for a
  substantive reply the owner did not write, the step pauses on a gate with a
  draft and the `edit` option (`GateConfig.draft`, `cognis/models/workflow.py`).
- Every executed action and stage records `authorized = pre | approved`.

## 5. Workflow `wait` step and resume (V1)

New step type `wait` in `cognis/models/workflow.py`:

```json
{"name": "await_approval", "type": "wait",
 "wait": {"key": "await_approval", "until_text": "The request is approved",
          "timeout_seconds": 259200, "on_timeout": "gate"}}
```

- `on_timeout` is `fail | continue | gate`.
- Entering `wait` pauses the task with pause type `watch`: no step session, no
  agent turn. `WorkItem.waiting = {kind: "watch", prompt: until_text, since}`;
  `WaitingKind` (`cognis/core/work_items.py`) gains `watch`.
- The pause exposes `{key, generation}`; `generation` increments each time the
  step is entered.
- Resume: `POST /api/v1/work-items/{id}/resume` with
  `{key, generation, outcome: "met"|"failed", evidence?: [{label, url|artifact_id}]}`.
  The controller tool `work_resume` takes the same arguments; its schema lives
  only in `cognis/tools/builtin/workflow.py`.
- **Authority:**
  - HTTP: the caller is the task owner.
  - Tool: the calling step's task has the same owner, and its origin is the same
    package configuration or document lineage as the target task's origin, in
    the same project.
  - Anything else: 403. A stale `key` or `generation`: 409.
- `met` continues; `failed` follows the step's `on_error`. Resume is idempotent
  per `(task, key, generation)`; concurrent resumes on two replicas continue
  once.
- A wait step has no outcome routes. To send a failed watch to remediation, set
  `on_error: continue` and route with a following `condition` on
  `steps.<wait>.outputs.outcome` (`met | failed | timeout`); a met watch skips
  the remediation step (*engineering preset* example):

  ```yaml
  - name: await_deploy
    type: wait
    on_error: continue          # a failed watch continues to the router
    wait: {key: await_deploy, until_text: "Deploy succeeded", timeout_seconds: 86400}
    stage: {id: await_deploy, label: "Watch the deploy", kind: watch}
  - name: route_deploy
    type: condition
    condition:
      if: "{{ steps.await_deploy.outputs.outcome == 'failed' }}"
      then: fix_deploy
      else: report
  - name: fix_deploy            # runs only for a failed watch
    type: run
    prompt: "The deploy failed. Find the cause and fix it."
    stage: {id: fix_deploy, label: "Fix the deploy", kind: agent}
  - name: report
    type: run
    prompt: "Report the result."
    stage: {id: report, label: "Report", kind: communication}
  ```
- Timeouts are owned by a lease-protected reconciler in `cognis.core.invariants`.
- Optional fields are omitted when unset, so pinned workflow digests do not change.

## 6. Watch evaluation (V6)

> **Partly built.** The merge settles a watch made with `watch.add`. Watches that
> belong to a pipeline stage are planned.

The package sweep's deterministic `merge` step evaluates watches; there is never
an agent turn per watch.

1. The pipeline workflow writes a `waits` row (§1) when it enters a `wait` step.
2. After the merge commit, one SQL query joins open `waits` with `links.state`
   and matches each `until.status_in` or `fail_on`.
3. For each match it calls `work_resume` once (`met` or `failed`) and closes the
   row.

Cost per sweep: one query plus one call per satisfied watch. Watch latency
equals the source's sweep cadence (`delta_minutes`).

## 7. Stage metadata and projection (V1)

Any step may declare `stage: {id, label, kind, owner_hint}`, `kind` in
`agent | gate | watch | communication | action`, `owner_hint` in
`agent | person | other`. Stage metadata never changes execution.

`WorkItem.stages[]` is computed on read from the effective workflow definition
and the task's step runs. There is no new table. Each stage is
`{id, label, kind, state, owner, started_at, finished_at, evidence}`.

- Several steps may share a stage ID (for example a communication run plus its
  draft gate); the stage takes the state of its latest step in workflow order
  that has a run.
- Only the latest generation of a step counts.
- `evidence` comes from the step outputs key `evidence`
  (`[{label, url|artifact_id}]`).
- A workflow without stage metadata has `stages = []`.

| Step run status (`StepRunStatus`, `cognis/models/task.py`) | Stage state |
|---|---|
| no run yet, `pending` | `pending` |
| `running`, `evaluating`, `rejected` (retry in progress) | `running` |
| `paused` | `waiting` (kind taken from the pause: gate, question, watch, credential) |
| `approved` | `done` |
| `failed` | `failed` |
| `skipped` | `skipped` |
| `cancelled` | `cancelled` |
| `superseded` | ignored |

The latest generation of a step is its run with the highest task attempt, then
run attempt, then start. `started_at` is the earliest start among the member
steps' latest runs, `finished_at` the completion of the run that gave the state
once it is terminal. `owner.kind` is `owner_hint`, else `agent` for agent,
communication and action stages, `person` for gates and `other` for watches; an
agent owner's `id` is the agent of the stage's last `run` step. Owner:
`cognis/core/work_stages.py`.

## 8. Pipeline declaration (V6)

> **Planned, not built.** The setup stores `pipelines[]` and generates no workflow
> from it. The presets ship no templates.

Setup config `pipelines[]` (presets ship templates; a setup picks, extends or
adds them). *Engineering preset* example:

```json
{"id": "fix_and_ship", "label": "…", "applies_to": {"kinds": ["issue"]},
 "agent": "<worker>", "authorize_default": ["investigate", "implement"],
 "stages": [
   {"id": "investigate", "kind": "agent", "label": "…"},
   {"id": "ask_review", "kind": "communication", "label": "…", "target": "team_chat"},
   {"id": "await_review", "kind": "watch", "label": "…",
    "until": {"link": "pr", "status_in": ["approved_green", "merged"]},
    "fail_on": [], "timeout_hours": 72, "on_timeout": "gate"}]}
```

At most 12 stages. The package generates one workflow per pipeline, with stage
metadata on every step:

| Stage kind | Generated steps |
|---|---|
| `agent` | `run` |
| `gate` | `gate` |
| `watch` | `program` that writes the `waits` row, then `wait` |
| `communication` | `run`, plus a draft gate unless authorized (§4) |
| `action` | `condition`, then `run` |

## 9. Server-side start, queue, cost (V2)

- `StartWorkRequest` (`cognis/api/models.py`) gains optional `pipeline` and
  `authorize: [stage_id]`; undeclared IDs return 422.
  `WorkItem.authorization = {stages, by, at}`.
- Controller tool `work_start`: same row resolution, duplicate guard and
  authority as `POST /api/v1/deliverables/{id}/work`; callable by a workflow
  running for the document owner.
- `work.agents[].max_parallel` (default 2). Over the limit the work item is
  `queued`; a lease-protected reconciler starts it when a slot frees.
- `WorkItem.cost_usd` and the finish payload's `cost_usd` sum Usage attempts for
  the item's task or conversation IDs. Any unpriced attempt makes the value null,
  never 0. F3's payload gains it as an optional field.

Shipped (V2):

- The item list declares `work.pipelines[]`
  (`{id, label, workflow, agent?, stages[{id, label, kind, authorizable}], authorize_default, when?}`,
  `cognis/models/rich_items.py`) from the setup's preset (§15); a task verb may
  run one with `pipeline`. `authorize` omitted takes `authorize_default`; a stage
  with `authorizable: false` (a `never` rule) is refused (422
  `stage_not_authorizable`).
- The record is `tasks.work_authorization`
  `{stages, by, at, pipeline, text, workflow_digest}`
  (`cognis/core/work_authorization.py`); `text` is the start sheet's instruction.
  The engine reads only `stages`: a gate step whose `stage.id` is listed passes
  as pre-authorized (`gate_evaluation.authorized = "pre"`, also in autonomous
  workflows) and its draft goes out as written; an operator approval records
  `"approved"`. The stages hold only while the task runs the workflow definition
  the start authorized (`workflow_digest`); a later revision or a replaced
  workflow asks again.
- `work_start` authorizes as `by = task:<id>` and never more than
  `authorize_default`; it is refused unless the exact call is a declared
  deterministic step (not a program's nested call), and the calling attempt must
  still be running in the transaction that creates the work. A document its
  owner does not own is not found (404). The idempotency key is scoped to the
  caller.
- Slots (`cognis/core/work_slots.py`): key (owner, document lineage, agent);
  admission under a PostgreSQL advisory lock with a `queued` CAS, on submit,
  when a dependency or a run ends and every 30 s (`core/invariants/work_slots.py`);
  queued work with an unmet dependency is skipped. A paused task does not hold a
  slot; when it resumes into a full slot it waits, because the execution claim
  starts slotted work only under the same lock and below the limit.
- Cost (`cognis/core/work_cost.py`): finished attempts with a complete USD
  valuation in the active projection generation; one unvalued, partial or
  unpriced attempt makes it null. Shown to the owner as `≈ $x.xx`.

## 10. Intake input (V5)

- Rich action input `{"type": "intake", "max_files": 10}`. Value:
  `{text ≤ 8000, links[] ≤ 20, files: [artifact_id] ≤ 10, recordings: [recording_id] ≤ 3, voice_text?}`.
- The server checks that the caller may read each artifact and recording.
- A recording resolves to its `recording_transcript` artifact, or to
  `transcript_pending: true` while the transcript is not ready.
- The UI is the chat composer (`ChatV2Composer`: attachments, mic with the
  existing transcription path).
- The PWA `share_target` opens `/share`, which lists the user's apps that
  declare an intake action.

## 11. Blocks (V4)

- `proposal`: `{type: "proposal", rows: {query}, apply: "<action>", dismiss?}`.
  - Row columns: `n, group, kind, title, meta, mode, selected, result, reason,
    proposal_id` (one non-blank `proposal_id`, required on every row).
  - Apply sends `{proposal_id, selected: [n]}` once per confirmation
    (idempotency key). The `apply` action declares exactly the inputs
    `proposal_id` (text) and `selected` (enum, `multiple: true`, listed
    options integers); `dismiss`
    declares only `proposal_id`. Write-time validation rejects anything else.
  - Static and PDF render: a table.
- `work_list`: work items whose origin is this document or its package
  configuration.
  - Grouped as `waiting_for_you`, `running`, `queued`, `done` (today), `failed`.
  - Each item is rendered with `WorkItemCard`.
  - Options: `limit` per group, `filter.agent`.

## 12. Item framework and command palette (V3)

- `ItemDeclaration` (`cognis/models/rich_items.py`) gains `holder_column`,
  `holder_kind_column`, `waiting_on_column`, slot `plan` (today / this week /
  later; `day_input` gets the planned day), `order: {run, rank_column,
  rank_input}`, `bulk: [slot]`, `group: {column, header_columns?, collapsed?}`
  (W1: a header per group with its count, collapse kept on the device, select
  the whole group; a grouped area page's query computes the header facts such as
  worst severity and since as columns), `detail.param` (a transient text param
  holding the open item's key), `detail.sections[]` (plain data blocks evaluated
  with that param) and `detail.page` (a page opened with it on a wide screen;
  back returns to the same row; a phone keeps a full-height detail).
  The authoritative field reference is the Rich skill's `living-apps.md`.
- Keys (the design report's map, as Linear and Superhuman): `j`/`k` move, `x`
  select, `⇧j`/`⇧k` extend the selection, `e` done, `s` snooze, `t` today, `w`
  this week, `a` ask, `d` start work (delegate when the list declares no work),
  `r` reply, `⌥↑`/`⌥↓` reorder, `⏎` detail, `n` new, `z` undo, Esc clears the
  selection, `?` shortcut sheet. Edit moves to the row menu and the detail.
  This is the `standard` profile of the generic Rich keymap (one owner,
  `ui/src/lib/rich/keymap.ts`). A reader may choose `vim` (user preference
  `display.keymap`, all devices; agents use `app_keymap`): `h`/`l` close/open
  the detail and collapse/expand groups, `gg`/`G`, `/` filter, `V` range,
  `u` undo; no standard key moves. Apps add keys with top-level `shortcuts`
  (key → `run`, `slot`, `page` or `param`+`value`; standard keys only with
  `override: true`), shown in the hint row, the sheet and ⌘K. The full table
  is in the Rich skill (`living-apps.md`) and `ui/DESIGN.md`.
- **⌘K is the existing Spotlight:**
  - Owners: `ui/src/lib/components/palette/CommandPalette.svelte` and
    `PaletteHost.svelte`; model in `ui/src/lib/palette/model.ts`; opener in
    `ui/src/lib/palette/open.ts`.
  - V3 adds one page-contribution API there,
    `contributePaletteItems(source, items) → dispose`. Items are of kind
    `action` with a `run` callback, listed first while the page is mounted.
  - No second command palette.
- An item's detail opens with the agent work on it as a timeline (`WorkRuns.svelte`); `r` on a
  row opens it. The mini chat opens from an entry's Open conversation, for the details.
- **Moving rows (V3b).** A list declares what a move means, each as a declared
  action validated at publish: `group.move` (to another group: lane, state,
  area; `value_input` receives the group value, `targets` add empty ones),
  `plan.days` (specific days besides today / this week), `delegate.targets`
  with `target_input` (owner and agent chips) and `receive` (rows moved in from
  another item list of the document). `order` keeps reordering. One destination
  model (`ui/src/lib/items/moves.ts`) feeds the drag (`ui/src/lib/items/drag.ts`:
  pointer drag, touch long press then move, drop indicator, insertion line,
  edge auto-scroll, a bar with the targets the list does not show, Esc or a
  release outside cancels), **Move to…** in the row ⋯ and the detail, and `m`.
  All three run the same action, so guards and authorization are identical; the
  row shows at its new place at once and undo comes from the action's `undo`.
  The Cognis app keys (⌘K, ⌘⇧K, ⌘F, Ctrl+Tab, Ctrl+`) are reserved for every app.

## 13. My Day status lines (V8)

> **Planned, not built.** The setting is stored; nothing writes the rows.

The board writes My Day's existing `morning` feed table: one
`kind='work_status'` row for the morning edition and one for the evening
edition. It never writes calendar rows or item content. It writes only when the
setup's `my_day_feed` is true.

With areas (§14), the status line counts per area that has a page, using the
areas' own labels, for example `Requests 3 · Monitoring 2 urgent` (owned by V8).

## 14. Areas and filters (V6 0.2.1, V7, V8)

An area is a named slice of the board, labelled by the setup (for example
Requests, Monitoring, Mail). **Separation rule:** machine-raised items (family
`signal`, §15) never mix into lists of person-authored work by default; they get
their own area, and Today collapses them to one line unless one is high severity.

### 14.1 Config (V6 0.2.1)

Setup config `areas[]`, evaluated in order; an item belongs to the first match,
else to the built-in `other`:

```json
{"id": "signals", "label": "Signals",
 "match": {"families": ["signal"], "kinds": [], "systems": [],
           "link_systems": [], "labels_any": [], "owners": [], "waiting_on": []},
 "presentation": "page",
 "lanes": ["needs_you", "waiting", "watch"],
 "sort": [{"column": "severity", "dir": "desc"}, {"column": "first_seen_at", "dir": "asc"}],
 "group_by": ["name", "scope"],
 "today": "high_collapsed"}
```

| Field | Values |
|---|---|
| `match.*` | AND across fields, OR within a list; an empty list matches anything. `families` matches `items.family` (§15); `kinds` the preset kind; `systems` matches the origin link's system; `link_systems` any link's system; `labels_any` the item's `labels`; `owners` and `waiting_on` the item columns (`me` = the board owner, `agent` = any setup agent). A match with every list empty is rejected. |
| `presentation` | `page` leads the menu of the Areas page (§16.9), `tab` follows |
| `lanes` | the lanes the area lists |
| `sort` | columns of `items`; at most 3 |
| `group_by` | keys of `items.attrs`, at most 2; empty = no grouping. The preset maps source fields to attrs keys (§15) |
| `today` | `all`, `high_collapsed`, `none` |

Limits: at most 6 areas. `id` matches
`^[a-z][a-z0-9_]{0,31}$`; `other` is reserved.

**Resolution order:** the setup's `areas`, else the selected presets' `areas`
(§15), else the **neutral default**:

| Area | Match | Presentation | Today |
|---|---|---|---|
| `signals` (label from the families' plural, default "Signals") | family `signal` | page, sort by severity then age | `high_collapsed` |
| one area per configured source, `id` = source id, label = the source's own `label` | `systems` = the source's system, any family except `signal` | tab | `all` |
| `other` | everything else | tab | `all` |

Whatever the resolved list, if no area matches family `signal`, the `signals`
area is prepended, so the separation rule holds without naming any domain.

### 14.2 Ledger additions (V6 0.2.1)

Additive to ledger v3; `schema_version` becomes `"4"` with `upgrade_from`
`["1", "3"]`; the upgrade only adds columns.

| Table | Added columns | Writer |
|---|---|---|
| `links` | `labels` JSON (list of strings), `attrs` JSON (source facts under core keys `name`, `scope`, `severity`, `started_at`, plus preset keys) | sweep |
| `items` | `family` (§15), `area`, `labels` JSON (union of its links' labels), `attrs` JSON (origin link's attrs), `severity` (`high`\|`medium`\|`low`\|NULL), `group_key` | merge |

- `family`, `area` and `group_key` are computed by the deterministic merge from
  the effective kind registry and `areas` (§15), for every item the merge touches and, after a config
  change (digest of the effective presets, kinds and `areas` stored in `meta`),
  for every open item in the same merge. No migration and no agent turn.
- `severity` comes from the preset's status definitions (each status may carry
  `severity`), else from `attrs.severity` mapped through the preset's
  `severity_map`.
- `group_key` is the `group_by` attrs joined with ` · `; NULL when the area has no
  `group_by`.
- The guard treats all six item columns as collected (sweep-owned).

### 14.3 Action kind (V6 0.2.1)

`WORK_ACTION_KINDS_VERSION = 2` adds `source.action`:
`{target, verb, keys: [link_key], params}`. A source offers only the verbs its
config lists (`sources[].actions[]: {verb, label?, kinds?}`); a preset's
`source_actions` give a listed verb its default label and kinds (the
*engineering preset* knows `acknowledge` and `silence` for its alert kinds). It
runs as the board agent, which reads every source, with the source's skill or
tool, on links of that source and the verb's kinds, and follows §4
authorization.
Board-only snooze stays `item.update`.

### 14.4 Pages, tabs and Today (V7)

- All areas share one document page, Areas (§16.9), instead of a page per
  `presentation: page` area: with Board, Updates and Recap beside them a setup
  could reach eight tabs, and a phone shows four.
- An area's `today` decides what Today shows of it (`on_today` in `focus.sql`): `all`;
  `high_collapsed` only what is urgent, which is high severity, or high or urgent
  priority (a signal that got worse is the person's move and urgent), the signals that
  are not in its top in the one collapsed line of the area that opens Areas; `none` nothing. What the person prioritised, placed or planned
  always shows. What Today leaves out takes no place in its top or Next up, is not in
  its counts, and stays on Areas and the Board.
- **Grouped area** (any area with `group_by`): §16.9.
- Analytics (§9 of the design report) gain an `area` split on every chart and
  table. Analytics labels are generic or config-derived: families, area and
  source labels, pipeline labels ("Agents by pipeline"), never kind names hard
  coded in the template.

### 14.5 Filters (V7)

A filter bar only on list pages (area pages, Plan, Agents), built from existing
Rich params and filter blocks (`cognis/models/rich_data.py` params,
`FilterBlock.svelte`, `FilterGroup.svelte`; phone: the Filters disclosure).
Each filter is a document param bound into the list queries as `$name`.

| Filter | Param | Values from |
|---|---|---|
| area | enum, multiple | `areas` config (only on Plan and Agents; an area page is its area) |
| source | enum, multiple | query over `links.system` |
| kind | enum, multiple | query over `items.kind` |
| owner | segmented enum | `me`, `agent`, `others`, `all` |
| waiting on | enum, multiple | query over `items.waiting_on` |
| lane | enum, multiple | lane vocabulary; default = the area's `lanes` |
| stage | enum | only on `work_list` (Agents), from `WorkItem.stages` (§7); see 14.6 |
| labels | enum, multiple | query over `items.labels` |
| freshness | segmented enum | `all`, `stale` (`last_verified_at` older than its source's cadence × 3), `source_gap` (its source is in the last sweep's `gaps`) |
| text | text, transient | `title`, `summary_md`, link keys |

Show a filter only when it has more than one value in the current data.

**Persistence:** the existing Rich view state: localStorage key
`cognis-rich-params:<document_id>` plus `?params=` in the URL
(`ui/src/lib/components/rich/live-data-controller.ts` `persist()`). It is per device and per
document. A param declared with `"scope": "page"` is remembered per page
(`cognis-rich-params:<document_id>:<page>`), so each list page keeps its own
filters (W2, shipped in V3). Text search is `transient` and not stored.
**Saved views:** not in v1 (none exist in the platform); the owner's "Save
filters as defaults" (`POST .../defaults`) is the only shared default.

### 14.6 Platform gaps

| # | Gap | Owner | Size | Needed by |
|---|---|---|---|---|
| W1 | Items framework grouping: `ItemDeclaration.group: {column, header_columns, collapsed}` with group headers, counts, per-group collapse and "select group" for bulk | `cognis/models/rich_items.py`, `ItemList.svelte`, `ItemListBlock.svelte` | M | grouped area pages; builds on §12 bulk (V3) |
| W2 | Page-scoped param persistence: param option `scope: "page"` stored under `cognis-rich-params:<document_id>:<page_id>` | `rich_data.py`, `live-data-controller.ts` | S | per-page filters on area pages |
| W3 | `work_list` props `filter.stage` and `filter.area` (area via the work item's origin row) and `group_by: agent \| state` | `WorkListBlock.svelte`, `rich_*` model | S | Agents page; V7 adds them later, not V4 now |

Not gaps: area pages (static pages from the package template), area tabs (static
section `tabs`), the collapsed Today line (a query row), multi-value filters
(`enum` with `multiple`), options from a query, and the phone filter disclosure.
No summary callout bound to a query exists; 14.4 avoids needing one.

### 14.7 Acceptance (owners as above)

1. V6 0.2.1: with no preset and no `areas`, a synthetic setup with two sources
   gets `signals`, one area per source (by its label) and `other`; signal items
   land in `signals`; a configured `areas` list without a signal match still
   gets `signals` prepended; the same ledger under the `engineering` preset
   lands its alert kinds in that preset's area; changing presets or `areas`
   recomputes `family`/`area` for open items on the next merge and writes
   nothing on an unchanged second merge; the 3 → 4 upgrade keeps every row.
2. V7: Today shows the one-line summary only while a `high` item of a
   `high_collapsed` area is open and never that area's other rows; a grouped
   area page groups by `group_key` and bulk-snoozes a group with one undo;
   filters narrow the lists and survive reload on the same device.
3. V8: the My Day line shows one count per page area.

## 15. Families and presets (V6 0.2.1)

### 15.1 Families (core)

The closed core set, versioned with the ledger. Every kind belongs to exactly
one family; core logic (separation rule, Today, defaults, analytics splits) uses
only families, never kind names.

| Family | Meaning |
|---|---|
| `task` | work someone does: a ticket, a case, a to-do, a change under review |
| `request` | someone asks someone: an ask, a review or approval request |
| `commitment` | a promise with a due date, either direction |
| `thread` | a conversation waiting on a reply |
| `meeting` | a calendar event that needs preparation or follow-up |
| `signal` | anything machine-raised: alerts, monitoring, notifications, job results |
| `document` | a document to read, write or sign |
| `update` | something to know, not to do; shown on Updates and closed after some days |

Lanes (`needs_you`, `waiting`, `watch`, `done`), owner, holder, waiting-on,
severity (`high`, `medium`, `low`), `group_key` and areas are core too.

### 15.2 Presets

A preset is a package file `cognis/system_skills/work-board/presets/<id>.json`
(*engineering preset*, abridged). Its kinds live in parts,
`presets/<id>/kinds-<n>.json` (`{"kinds": [...]}`), each its own settings row
`preset_<id>/kinds-<n>`, so no settings value outgrows the data result cap:

```json
{"id": "engineering", "label": "Software engineering", "version": 1,
 "families": {"signal": {"one": "alert", "many": "alerts"}},
 "kinds": [{"kind": "pr", "family": "task", "label": "Pull request",
            "statuses": [{"status": "approved_green", "lane": "needs_you",
                          "definition": "…; evidence: …"}]},
           {"kind": "alert", "family": "signal", "label": "Alert",
            "statuses": [{"status": "firing_critical", "lane": "needs_you",
                          "severity": "high", "definition": "…"}]}],
 "link_roles": {"pr": "record", "issue": "record", "alert": "signal"},
 "attrs": {"alert": {"name": "alertname", "scope": "site"}},
 "severity_map": {"critical": "high", "warning": "medium", "info": "low"},
 "areas": […],
 "pipelines": […],
 "source_actions": [{"verb": "acknowledge", "label": "Acknowledge", "kinds": ["alert"]}],
 "own_move": […]}
```

- Setup config `presets: [id]` (ordered, at most 3). The effective vocabulary
  is the presets in order, then the setup's own `kinds`, `lanes`, `areas`,
  `pipelines` and `sources[].actions`; a later entry for the same kind/status,
  area id, pipeline id or verb wins. A setup can extend a preset without forking
  it.
- A source's `kinds` must resolve to a kind of the effective vocabulary; an
  unknown kind without a setup `kinds` entry is rejected at setup with the list
  of known kinds.
- Built-in presets in 0.2.1:
  - `engineering`: the kinds and statuses 0.2.0 ships as package defaults
    (`pr`, `review_request`, `issue`, `ask`, `alert`, `meeting`, `deploy`), its
    lane mapping and own-move rules, areas Operations (signals, grouped by
    `name`, `scope`), Engineering, Communication, the `fix_and_ship` pipeline
    and `acknowledge`/`silence`.
  - `general`: `request`, `approval`, `commitment`, `thread`, `meeting`,
    `document`, `notification` (family signal), with statuses such as
    `unanswered`, `waiting_reply`, `answered`, `pending_approval`, `approved`,
    `due`, `kept`; areas from the neutral default; pipelines `reply`,
    `follow_up`, `prepare_meeting`.
- Without a preset the setup gets only core families, the neutral default areas
  (§14.1) and every kind it declares itself; there are no built-in kinds.
- **Upgrade:** setups created before 0.2.1 get `presets: ["engineering"]`
  written by the package upgrade, so their kinds, lanes and pipelines behave as
  before. A production setup is the engineering preset plus its overrides.

### 15.3 Core boundary and contract test

- Core = every file of the package except `presets/`, plus
  `cognis/core/work_actions.py`, `cognis/core/work_stages.py`, the `proposal`
  and `work_list` blocks and the board template's UI strings in `locales/`.
- UI strings come from core words (item, request, signal, area, lane) or from
  config labels; no template string names a domain object.
- Contract test (V6, `tests/unit/test_work_board_generic.py`): grep the core
  files, case-insensitive, for `\b(pr|prs|pull request|issue|issues|deploy|
  deployment|alert|alerts|incident|ticket|tickets|review_request|ci|commit)\b`
  and fail on any hit outside an explicit allowlist of line patterns (for
  example the word "issue" in an English sentence about something else). It also
  loads each preset through the same validator as setup config and asserts the
  neutral setup (no preset) has no kinds.
- The design report's mockups show the engineering preset; a V7 capture set
  must include the `general` preset and the neutral default as well.

### 15.4 Deltas for phases in progress

- **V6** (ledger and registry, in progress): move the `status_lanes` seed and
  `lane_map` definitions out of `lanes.sql` into `presets/engineering.json`;
  `lane_map` reads the effective vocabulary from `meta` (`presets`, `kinds`,
  `lanes`); add `items.family` and the other §14.2 columns in ledger v4; replace
  `LinkRole` with the core roles (§1) and map preset link kinds to them; bump
  action kinds to version 2 (`record.*`, `source.action`, target type
  `records`) with the upgrade rewrites in §2 and §3; move `fix_and_ship` and
  any engineering wording in `act.md`, `enrich.md`, `interpret.md`, `guard.sql`
  and locales into the preset or generic text; write `presets: ["engineering"]`
  on upgrade; add the §15.3 test.
- **V4** (`proposal`, `work_list`): no change; both blocks are already
  kind-agnostic. `work_list` filter and grouping props stay W3 for V7.

## 16. Board pages, rows and verbs (V7)

### 16.1 Today

Today follows the morning brief and opens on the board's
name. Under it one bound markdown block: the first decision on its
own line (`next step: title.` in bold, then why), then the board's summary line as
fine print: counts per section (top, next, more for you, waiting, signals, watch,
cleanup) and what was read, naming only the sources not read in full. Below, in order:
open proposals, **Top 3 today**, **Next up**, **Requests** (`request` and `thread`
items for the person not taken on; a commitment is the person's own promise and stays
in Everything else; numbered `1.`, `2.` … for bulk triage, first 5), **Your work**
(the person's own `task` family items outside Top 3 and Next up that they move, first
8; their waiting work is in Everything else, work an agent is doing in Agents now),
**Resolved since yesterday** (done in the source or by the person in the last 24 h,
first 5) and **Everything else** (one closed line per group with its count that opens
in place, live and in the static view: needs you and signals per area, then waiting,
deferred, watch and cleanup). Every row has a next step; a waiting row without one
from the curation says to follow up with whoever it waits on. Empty sections, empty
proposals and an idle Agents now render nothing (`hide_when_empty`). On a wide screen
a rail holds quick input, the calendar, **Agents now** (`work_list` with `filter.items`:
only work started on an item, never a sweep) and promises; a
phone stacks it below. A signal group and a "needs you" group open the Areas page on
their area (§16.9); the line that says when the sources were read opens Sources.

### 16.2 Row anatomy

Priority glyph → kind/state icon (the preset status's `icon` and `tint`) → title; a
note line (why → next step); a meta line: reason, source icon with the source's label,
the short key (left out when it is a code no person reads, a UUID or a message ID; then the source is named) and how long the item has been quiet, always a duration (`3 d idle`;
a row of an unavailable source is dimmed and the summary line names the source), owner chip (`holder → waiting on`, the person as You), due. A list
without a done gesture (Sources, Resolved) leads with the source's picture instead of a
check.

### 16.3 Verbs

The core verbs are `review`, `reply`, `implement`, `plan`, `investigate`, `follow_up`,
`track`, `explain`. A kind lists its own (`kinds[].verbs` in a preset or the setup),
else its family's (task: implement, plan, investigate, explain; request: reply, review,
track, explain; commitment: follow_up, track; thread: reply, follow_up; meeting: plan,
explain; signal: investigate, explain; document: review, explain). The row's first two
show as buttons (`ItemWork.inline`), each opens the start sheet on that verb; the
static view shows them as labels under the note. No UI
string says task, workflow or step.

**Something else…** (`request`) is one verb of the item lists, not of a kind or a preset, so every
item has it, last in the start sheet and in its menu. The person's text is required. The server's
brief (`rich_work.compose_brief`, `_request_rules`) gives the item, says how to carry the words out
and ends with the words unchanged; the work is titled with their start, and `w.runs.title` keeps
that for the Agents page. Only a person starts a request, since its text counts as permission. An
open earlier request on the item is refused (`work_open`), never handed the new words silently.
The agent changes the board with the actions the verb names, as `deliverable_action_run`; the run
carries the person's name, so the actions that write private notes refuse an agent
(`notes_by_person`).

`snooze` takes an optional `remind` text (`w.reminders`). At its end the item is the person's move
again, with the text as its reason, whatever its source says by then, until Done, Drop or undo.

### 16.4 Source images

`sources[].image` is an image file of the person's (`x-cognis: artifact`, so the person
picks it in the reviewed config). The board template declares a hidden image column
`source_icon` whose `images` the setup fills from the config; a row naming the file
shows it (`ItemSource.icon_column` resolves an image of the list's image column by its
ref). A setup document may show the files the person picked (`PackageApplier`, own
files). The setup agent fetches the service's icon once from the source's own domain;
nothing loads from the web when the board renders, and no vendor mark ships in core.

### 16.5 Board (Kanban)

The Board page shows open work (never signals, meetings or updates) as a board: an
item list with `group.layout: "columns"` (`w.kanban`). Columns come from the setup's
`board` (else the last preset's `board`, else the default in `lanes.sql`, which both
bundled presets use): Backlog · Inbox · Ready · In progress · In review ·
Done by default. The column is, in order: a person's move (`board_moves`, by
fingerprint, so it holds until the item changes in its source; marking the item done
is a move to Done, and moving it to another column reopens it); Done for finished
work; the item's own board status from its source (`attrs.board_status`, matched by
column id, label or one of the column's `aliases`, such as Todo for Ready), so the
board agrees with the team's and the Stuck badge says how old it is; Backlog for old
work, so it never looks active (Today's cleanup, or idle past
`curation.cleanup_after_days` in any lane, with cleanup's exceptions: due within two
days, or a priority or place the person set); the
preset status's column (`statuses[].column`); else the first column that is not
Backlog. Done shows work done in the last 7 days. Swimlanes are
the item's area. A card shows its age once: the badge (`N d idle` over 14 days, `Stuck N d`
over 30), else in the line of its source; and its status and the linked record. It leaves out what
the page already says: the source's name beside its icon, a status that only repeats that a Ready
item is the person's, and the person as holder. With one lane there is no lane heading. Filters (`board_view`): My items (default:
the person owns it or it waits on them), Moved since yesterday, New without owner,
Everything. Dragging a card or Move to… runs `move_column`; only a person moves, onto
a column of the board (guard `move_invalid`, `move_by_person`).

Where one column fills most of the screen (a phone), the board opens on the first column
after Backlog (`group.start_after`), which is old work, and remembers per device the
column the reader left it at.

### 16.6 Updates

The `update` family is news: other people's merged changes, releases, closed issues,
deploys, signals resolved overnight, top-level team posts, mentions that ask nothing
and announcements (engineering preset; the general preset has posts, mentions and
announcements). Noise (bots, CI mail, calendar replies, newsletters, warnings,
thread replies, the person's own acts) is a collection rule in the preset, not code.
An update is never Today's work (`board_focus` bucket `update`). The curation gives
each one an importance (priority) and merges several of one group (`attrs.group`)
into one story (`merge_into`; the story counts them and folds their titles), so a
day has 5 to 12 stories; releases and deploys stay their own. `w.updates` sizes a
story by importance: urgent is a hero, high large, the rest compact. The page shows
stories (news cards, `size_column`) beside a narrow feed of compact ones (who, one
line, time); a phone stacks them, stories first. An image is a file captured once at
collection (`attrs.image`, purpose `work_board_story`), never a web address. "N new
since you last looked" counts updates after the person's `updates_seen` mark, which
`mark_seen` sets (only a person).

### 16.7 Stored focus

Pages never compute the focus. The live views (`w.focus_live`, `w.kanban_live`) chain
dozens of joins, and DuckDB pins about 8 MiB per join input whatever the row count,
so a page computing them took 200 to 500 MB of the evaluator's 512 MB. Each write
stores them instead: `refresh.json` (the one refresh, three tables: `focus_rows`,
`kanban_rows`, `focus_state`) runs in the same commit as the sweep merge, the
curation, the apply workflow and every board action that changes what the focus is
computed from (items, prefs, tracked, board moves). Pages read `w.board_focus` and
`w.kanban`, plain views over the stored rows. The stored rows carry the values of
the refresh (bucket, rank, firing_days, idle_days); the page queries compute their
own age labels from the stored timestamps. The curation reads the live view.

Time rules change buckets between writes. `focus_state.until` is the next such time:
each row's `bucket_until` (a signal's 24-hour window and next firing day, a deferral
ending, due in two days), each card's `kanban_until` (moved, new, the Done window), a
snooze ending, and the next day start in UTC and in the board's time zone.
`focus_state.config` hashes the settings and the package SQL digests (meta without
the sweep request). The sweep's precheck (`plan.sql` output `refresh`, every 5
minutes, all day) runs the refresh step when `until` has passed, the settings
changed, or the last refresh is older than 30 minutes (or claims a later time),
without calling a model. A settings change therefore shows within 5 minutes, and
stored rows a writer changed by hand last at most about 35 minutes; the guard checks
only that `focus_state` has one row. The release gate keeps every page binding within
150 MB.

### 16.8 Filters and search

Today, Board, Areas, Agents and Sources have an `item_filter` bar (a generic Rich block): one
row that never wraps, with the search, quick filters and a **Filter** button. The button opens
every facet in one panel (a sheet on a phone): area, source, kind, owner (you, agent, others,
nobody), waiting on, state (stage on the Board), priority, labels and freshness (no recent
activity, source not read, source removed: no longer read), and the Board's Show. The search reads title, summary, key, links
and people. All of it narrows the rows the lists already have (`f_*` columns), so it costs no
query. A facet shows only with more than one value on the page. Choices are remembered per page
on the device; the search text is not. `/` focuses the search. Today's Add work ends the bar.

Quick filters are the page's five kinds with the most rows (`quick_column`), counted over all
rows. Before them stand the person's own (`filters`, §16.8.1); what is active and shown by
neither is a chip with a remove button, beside `29 of 63` and Clear. While a filter is active
the Board leaves out columns without a match. Rows of open
lists are Spotlight results while the board is open. Copies say that filters work only
in the live document.

#### 16.8.1 Saved quick filters

`w.filters` holds a page's own quick filters: `id`, `page`, `name` and `filter`, the JSON of what
narrows (`facets`, `search`, `params`). They live in the ledger, so they follow the person to
every device and an agent can add one (setup.md, Quick filters). `save_filter` and
`remove_filter` write them; `guard.sql` allows known facets only, a name once per page and 12 a
page (`filter_invalid`, `filter_limit`). The chip is on while the bar holds exactly its filter.

### 16.9 Areas

One page for every area, after Recap and before Sources (upkeep, so it is the page a
phone hides behind the arrow). Its title is the area menu (`select` with `variant:
"title"`, param `area`) with the open count of each area; areas with `presentation: page`
come first, then the rest, then Other. The param is remembered per device and is part of
the address, so a link opens an area: `?params={"area":"<id>"}#areas`. Spotlight offers
each area while the board is open. The page has a query `when`: it exists once any item
belongs to an area other than Other.

Open items (`w.board_focus` without hidden and updates) of the area's `lanes` show with
Today's rows and actions and the filter bar without the Area facet. `focus.sql` stores
per row what the page needs (`in_area`, `area_grouped`, `area_rank`, `flapping`,
`offers`), so the page joins no vocabulary view.

- **Without `group_by`:** sections by lane, each in the area's `sort`.
- **With `group_by`:** the group is the unit. Closed groups show the worst severity, the
  longest firing time and the count; the group with the first row by `sort` leads. A
  group's rows can be selected at once for done, snooze, priority and drop.
- **Acting in the source:** the group has a button for each verb that every one of its
  rows takes (`w.source_verbs`). The button names more objects than rows when a row
  stands for several, and the whole group when a filter or the list's limit hides some.
  `source_group` writes a proposal of origin `board` with one `source.action` per source
  and then approves it as the person who tapped, in a second write, because the guard
  never takes an action already approved. The second write approves all of it or, when a
  part was deselected or is no longer allowed, nothing: the proposal then stays open on
  Today. The board agent runs it like any approved action (§14.3).
- **A tap acts on what was shown, once.** The row carries `group_scope`, a digest of the
  group's members, the objects each verb would act on and how many requests the group
  had. The action computes it again, takes the
  objects from the same stored rows and refuses a tap whose digest differs, so a member
  that joined, resolved or moved, or a second device after the first request, never
  changes what is approved. While a request is on its way the group says so, offers no
  button and refuses another. Objects that closed after the approval are named to the
  agent as left out (`closed_keys` in `claim.json`). A run that stopped without a result
  is failed, never repeated by itself, and the group says so for a day. Rows without the
  `group_by` values group by title. A verb the setup sets to `never` for a source of the
  group is refused.
- **Phone:** a closed group is one line with a menu (⋯ or a swipe left) for
  its verbs and Select group; an open group shows the verbs as buttons. A swipe only
  opens the menu, because these act outside the board.
- **Quiet:** resolved signals are not open, so they do not show. A signal closed at least
  twice in the last day and open again is flapping: it sorts last and says so. Today's
  own rule for new critical signals does not change.

An area with nothing open says so in one line.

The page shows ‹ Back only when a link opened it, never after its tab.

### 16.10 Agents

The page of all agent work on items, before Sources. Agent work is what was started on an item
with a verb (origin anchor `work:<verb>:<key>`); what the board does to itself (`action:<name>`:
sweep, drop, done, apply) never is, and the server leaves such an action out of the work lists
once it finished with nothing to show. On top the live work (`work_list`: waiting,
running, queued), below it what finished, newest first, from `w.agent_runs` over `w.runs`, where
`record_work` keeps one row per work. The page's bar filters by verb, agent, state, source and
area, and its search reads the results. A run names its item by title, else by the source object's
title, else by its key, so nothing is lost when the item closes, merges or leaves the board. A
tap on a row, live or finished, opens the card of its item with that work open: the page's hidden
list `run_item` selects the item by the transient param `open_work` (a work ID, or the item's key
for live work) and shows only as that card. Today does the same for Results to read and the live
work (`run_item_today`, a copy). Work whose item is not on the board opens in the same card on its
own. A link to the page with `open_work` set to a work ID opens that card as the page loads;
`w.runs` keeps the first 2,048 characters, and says so where the rest cannot be read. An item's
detail lists the work by the item's key, so an item that comes back has its earlier work.

`to_read` is a finished result that asks something or names a deadline (a word list, not a
judgement; a cut result counts) while no open item shows it. Today lists these under Needs you
as **Results to read** until Seen (`result_seen`, with undo); closing the item does not count as
seeing the result. Seen holds for the answer shown (`revision`): a new one is unread again.

Week (a Today/Week switch on Today that only looks ahead) and Insights (under Recap) are not
built; neither gets a tab.

## 17. Recap

What the person did, told so it can be read aloud at a standup, and a record that can be
asked about later. The Recap page replaced Activity, whose tables fold at the end of Sources.
My Day's evening recap covers the person's whole day for themselves and Journal's weekly
review covers the journal; neither feeds this page.

- **Record** (`recap.sql`, no sweep prunes it): `acts` holds one row per thing done to one
  object, `act_reads` which days of a source were read, by part, as `complete`, `partial` or
  `none`. Collectors stage both (`sources[].activity`, contract in setup.md, Recap);
  `acts.json` adds what the board knows itself and settles them.
- **Performer** (`acts.who`): `me`, `agent` or `unknown` (done under the person's account by
  someone the source cannot name). It is never guessed. A finished run on the same object, an
  agent's own row in `agent_acts` or the person's own Done turns unknown into a name; the
  unknown row goes, so nothing counts twice.
- **Writing**: after the curation, or when there was nothing to curate, `recap_open` lists the
  periods that are due (`recap_due`), one agent turn writes them and `recaps.json` keeps the
  lines their evidence supports. "I" needs a fact of the person, an agent's name a fact of that
  agent, such a line rests on no unknown fact, and every cited fact must exist. "We" may rest on
  facts of anyone: an unknown one was done under the person's account, by them or by an agent
  working for them. Words such as "fully" need a fact that has one, and wording that names no
  change is dropped. A sentence that
  something did not happen needs an open item as evidence, since facts only show what was done.
  It holds for the day that item was last verified, and only when the sweep that writes it read
  the source completely and saw the item, and every day in between was read completely; the line says the day unless it is today and the period
  runs up to yesterday. The wording checks fail
  closed: any negation needs that evidence, and a sentence without a subject counts as the
  person's. They know English and Czech, so the recap is written only in these. Whether the
  wording fits a fact is the writer's part, and each sentence opens to its facts. A failed recap never fails the sweep.
- **A cause is not a fix**: "fixed" or "resolved" needs a fact of finished work whose line does not
  say that the fix still waits. A line that says the fix waits may stand among what was done, only
  with the open item cited.
- **A period ends with its last day**: a line of an earlier period may cite an open item only when
  that item has not changed since the period ended, and is then dated by that end.
- **Open work it may name** (`w.recap_allowed`): items of sources without chats; items of a removed
  source that had none (`w.known_sources` keeps what the setup said), with the day they were last
  read; and what the person added by hand, only when each link of the item and of the inputs that
  wrote it is known and none is a chat. Anything unknown counts as a chat.
- **Order**: `recap_facts` puts finished milestones and large pieces of work first, then finished
  work with several facts, then single changes, computed from the facts; the writer follows it. An
  agent's run passes on the first sentence of its result, unless its item also links a chat.
- **Periods**: a day is a working day with something in it plus the days off after it, so Monday
  covers Friday and the weekend. A working day is skipped as a day off only when every reporting
  source was read for it. The board itself writes that nothing was recorded on it.
- **The person's edits**: a recap with an edited or left-out line is never rewritten; the page
  says how much was recorded since.
- **Team spaces** (`w.team_spaces`): what happened in a channel or another shared room is work,
  however few people are in it, and needs no member count. The setup names them in
  `activity.spaces`, each also one of its `parts`; a row's `space` must be one of them, or the
  row counts as a chat. `parts` alone is not enough, since a part can be a search that returns
  one-to-one chats. Mail and meetings count whatever their size unless they are private.
- **Private**: one-to-one chats, chats of two or fewer people and private events are not
  stored: the guard refuses them already in the stage. A source is taken for a chat unless its
  setting says `conversations: false`, and nothing the board itself knows of a chat (items,
  approvals, runs) enters the recap. Of an item that links a chat besides its own source, only
  that source's title and status are used, never the curation's, a proposal's or a run's words. Refusals and the log never quote a line's words. Accepted events are listed as on the calendar and support no sentence.
- **Known gap**: agent work in other chats and tasks is not collected. The project task list
  carries no times, so it cannot be a source; the agents' own rows cover it.

## 18. Notes on items

The person writes private notes in an item's detail. The ledger table `notes` holds them.

- They belong to the item, so closing, moving or reopening it leaves them alone, and an item
  shows the notes of items merged into it. The search finds them. The log records that a note was
  added, never its words. Only the author edits or deletes a note.
- **Who reads them**: everyone in the board's project and the agents configured for the board.
  The server leaves them out for public links, people the document alone was shared with, exports
  and stored snapshots (`item_notes_for`), and refuses a live-app export, which would hold the
  whole ledger.
- **Agents** that start work from the item get its notes in the brief, quoted and marked as the
  person's, with the rule never to pass them on. The guard refuses an action outside the board that
  holds the text of a note (`note_copied`), when it is written and when it is authorized.
- **Accepted limits**: the owner can share the data file by link, and its earlier versions keep
  edited and deleted notes; the field says so. An agent may quote a note in its own output on the
  board (a result, the recap, a proposal's title), which everyone the board is shared with can
  read. A reworded note, or a very short one inside a longer
  text, is not recognized.
- **Not included**: sending a note to the item's source (0.2.34 and 0.2.35 had it; their comments stay
  as private notes), notes from or to a notes app.

## 19. The board's chat

The board declares a document chat (`chat` in `board.rich.json`; contract: "Document chat" in
`docs/guide/rich-deliverables.md`). There is no second kind of chat: the agent is the board agent,
the step profile `system:document-chat`, and every action runs as the reader through the same
admission as its button.

- `actions` lists what changes the board itself. Left out: `apply_proposal`, `toggle_action` and
  `source_group` (the person approves what leaves the board), `record_work` (runs only when work
  ends), the inverse actions (Undo runs them), `recap_ask` (opens its own chat), the filters, and
  `link_journal` and `refresh_item`, which no button runs.
- `guests: hidden`: who may not run the board's actions sees no chat. Every member of the
  board's project can run them, so every member can chat.
- The owner's chat also has `document_work` for the verbs of a row (docs/specs/work-items.md).
  A project member's chat runs the board's actions but starts and sees no agent work there.
- A turn starts with the start of the Overview's data. The agent finds other rows with
  `document_read` (`page`, `find`): a board of 200 items holds about 500,000 characters of data.
