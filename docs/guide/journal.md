# Journal

The Journal remembers what must not be forgotten: promises, reminders,
decisions, deadlines and things you wait for. It knows when to look at each one
again and which agent handles it.

![Journal with sample data: one line to add something, then the lists Decide, Deadlines and You promised](../assets/screenshots/journal-lists.webp)

You use it by talking to your agents. Say "Remind me on Friday to call the
printer", or "I promised Anna the slides today". The agent writes the item down
and comes back to it in time. You can also type it into the page yourself.

The first half of this page is for everyone. From *Set up a journal* on, it gets
technical.

## A tour of the pages

| Page | What it shows |
|---|---|
| **For you** | One list per kind: Decide, Deadlines, You promised, Reminders, Other, You wait for others, Snoozed, Coming up. Empty lists are hidden |
| **Agents** | What your agents handle or wait for, and what they did this week |
| **History** | What was closed and changed, and what you did yourself |
| **Activity** | Everything that happened, for a day, a week, a month or a year |
| **Checks** | Which sources are read, when, and whether the last read worked |
| **Garden** | The same data as a garden: finished items are flowers, open ones are weeds |

![Garden page of the Journal with sample data: flowers for finished items, weeds for open ones](../assets/screenshots/journal.webp)

On an item you can choose **Done**, **Snooze**, **Edit**, **Hand to agent** or
**Drop**, and **Decide** when there is a choice to make. The buttons save your
change at once and need no model. An agent may then act on it. Done,
Snooze and Drop can be undone.

## How it works

![How the Journal works. Checks read mail, calendar, chats and tasks every 30 minutes during the day without a model. Agents also write items from a chat. Both write to the Journal, which holds open items, who acts and when to look again. A step without a model asks whether anything is due and stops if not. Otherwise the item's agent, the handler, acts on it. The dashboard, My Day and a text copy read the Journal. An optional weekly review proposes improvements](../assets/images/cognis-journal-architecture.svg)

The data is in a DuckDB file. Agents and fixed steps read and write it with SQL,
and Cognis keeps its revisions. Use one journal per scope, such as your own agents
or a project. Access depends on the file's grants and on what the acting person or
agent may do.

The Journal does not replace notes or memory. Notes hold prose and knowledge.
Memory holds context and preferences. The Journal holds what is still open.

The journal has exactly two jobs.

- **Ingest.** The collector runs configured read-only checks, by default every 30
  minutes from 7:00 to 21:30, without an LLM, and updates the journal. Targeted checks write finished
  items, such as calendar events or a reply in a thread you wait on. Sweep
  checks look for recent changes in mail, chats and task lists and write
  **triage items**: pointers to new content that needs judgment. The journal
  never stores the message text.
- **Action.** Handler schedules check deterministically for their own due
  items; only when there is work do they start a task with an agent step.
  Triaging new content is one more kind of due item, handled in the same run
  as event preparation or a reply you were waiting for.

Briefs, summaries and plans stay outside these jobs and only read the journal.
An optional weekly improvement review (see Improvement review below) reads the same
evidence and proposes changes as decisions for you; it changes nothing itself.
New mail, chats, tasks and events that are not urgent wake a handler at most once an
hour by default; when nothing is due, no agent runs. A journal revision, a
calculated wake time, and a safety poll can trigger a handler precheck. The
agent that wrote an item normally handles it; a handoff changes `agent_id` and
records a handoff event. The handler checks the source before acting. Small
actions need the authority recorded on the item; substantial work goes into a
task carrying the instruction and source references.

Due work never starts a turn in a conversation; a handler or the task it
creates continues work begun in a chat, and only the task's result delivery
reaches the conversation. So an item from a chat (`source = 'chat'`) always names its
conversation in `source_ref` (`conv_...`); the guard rejects one that does not.
Before writing an item that continues such work, the agent saves the state of
the work in artifacts (a research diary, notes, a branch, a ledger) and lists
them in `data.context`; the transcript alone is not the state. `data.deliver_to`
is the conversation the result goes back to; without it, the result reaches you
on your preferred channel. When the item is due, the handler reads the last messages of that
conversation and the `data.context` references before it acts, and a task it
creates carries `source_ref`, `data.context` and the instruction and delivers to
`data.deliver_to`, or to your preferred channel. The guard checks this when an item is created; items written
before the rule keep working. A `waiting_for` item on a mail thread uses
`source = 'mail'` with the thread ID in `source_ref`.

![The life of a Journal item. It is written by you, an agent or a check. It waits, and nothing looks at it before its time. It becomes due when its time comes or a check sees a change. Its agent or you handle it. Snoozed or handed over, it waits again. Otherwise it is done or dropped. You can reopen it, and a check reopens it when its source changes](../assets/images/cognis-journal-item-lifecycle.svg)

`next_at` decides when an item comes back. While it is in the future, normally nothing
looks at the item. A handler that cannot finish sets a new `next_at` (snooze,
or wait for someone) or hands the item to another agent. A check whose source
changes reopens a closed item by writing it again.

A **watch** expresses “when X happens, do Y.” The agent records the instruction,
its precise authority and expiry, then uses an existing check or adds a
one-shot check. If no check can see the event, it sets a time to look again.
It does not create a separate polling schedule for each watch.

Every `data_sql` write batch is checked by the journal's `cognis_guard` before
publication. A rejected batch publishes nothing. This catches mistakes; it is
not a security boundary against a hostile writer. Permissions and Intaris
still apply. See [guarded SQL writes](rich-deliverables.md).

## Set up a journal

The journal is the **Journal** app (package `cognis.journal`, see
[Packages and apps](packages.md)). In each agent's editor, select **Cognis
Journal** under **Skills** and save; attach it to every agent that writes or
handles journal items, including the collector.

Open **Apps**, choose **Store**, then **Journal** and **Set up**. You can also
ask one of your agents: it reads the package with `package_get`, computes a plan with
`package_plan` and, when you asked for the setup or change, applies it with
`package_apply` and tells you what changed. Ask only what would change and it
shows you the plan instead. Nothing changes until a plan is applied.

The settings are:

| Setting | Meaning |
|---|---|
| Collector | The agent that runs the checks, and its schedule (default every 30 minutes, 07:00 through the 21st hour). |
| Handlers | The agents that handle items, each with its working days (ISO weekdays, 1 Monday through 7 Sunday), safety poll (default hourly, 07:00 through the 21st hour) and on/off state. Each can use one of its agent's profiles; without one, the agent's own setting applies. |
| Time zone, quiet hours | Fixed when the journal is created. |
| Language | `en` or `cs`. A change updates the dashboard through a normal plan; item titles stay as written. |
| Triage rules | Your own rules for triaging new mail, chats and tasks, as free text: the language of item titles, which calendar to use, what to keep private. They are added to the handler's instructions. |
| Follow up on new mail and events | How often new mail, chats, tasks and calendar events may wake an agent (default 60 minutes). |
| Weekly review | The optional improvement review (see Improvement review below), its agent, an optional profile of that agent and its schedule (default `0 18 * * 0`). |
| Markdown export | An optional export document, its agent and schedule (default 06:00). |

Applying creates the journal, write access for the handlers, the collector and
the review agent, the workflows, the schedules and the dashboard. The
dashboard runs as the collector, so its buttons write the journal. Checks are
added separately (below). Schedules the app creates or changes act with your
approval, so their prechecks run.

**Reconfigure** in the app the same way: change a setting, review the plan
(only the changed schedules, grants or settings appear as changes) and apply.
Removing a handler deletes its schedule. Applying a plan after a Cognis update
also installs the newer collector program, journal views (`v_export_markdown`,
`v_notice`) and guard; no manual SQL is needed.

**A journal set up earlier** with the retired `journal_setup` tool is adopted
in place: choose **Adopt existing** and pick the journal. The plan keeps every
schedule's cron, working days and on/off state, the dashboard and its
revisions, and the installed checks. A schedule that was created or last
changed outside your own chat (its prechecks are bypassed) appears as an
update with `repair_provenance`; applying the plan lets its prechecks run
again. When two schedules fill the same place (for example two collect
schedules), the plan asks which one to keep; the other stays as it is,
unmanaged.

**Removing** the setup deletes its schedules and workflows and the write
access it added. The journal and the dashboard stay in your Library.

## Checks and recipes

A check works with any read-only tool, whether it returns JSON or plain text.
The agent writes the check's transform once, against the tool's real output,
and tests it. From then on the collector runs it on schedule without an LLM.
A recipe is a ready-made check for a common tool, not a requirement.

![Adding a check in five steps. The agent tries the tool and reads a real answer. It writes the rule, SQL that turns the answer into items. The rule is tested on the real answer, and a failed test stores nothing. The check is stored in the journal. From then on it runs on schedule with no model. If an answer is not understood, the check fails visibly, leaves its items as they were, and by default turns itself off after five failures in a row](../assets/images/cognis-journal-check-setup.svg)

Ask the agent to call `journal_add_check` with `journal`, a unique `check_id`,
`agent_id` for the items' handler, and either a `recipe` with `params` or a
custom `tool`, `args` and `transform_sql`. The tool must be read-only;
`manage_schedules` is allowed only for `list` or `status`. The call adds the
check's tool to the collector workflow, and the scheduled collector must
itself have access to every enabled check tool. Use `dry_run: true` to preview
a check. For a one-shot watch also supply `item_id`, `one_shot: true` and
`expires_at`. It fires when the transform returns a row; `item_id` alone does
not update the watch.

Before it stores anything, `journal_add_check` tests the check: it calls the
tool with the check's arguments, runs the transform on the output and reports
the number of rows and a few sample rows under `test`. A transform that fails
on the output, or output that it does not understand (see below), refuses the
call and writes nothing.

| Recipe | Tool | Purpose |
|---|---|---|
| `crew-health` | `manage_schedules` | Failing, auto-disabled, precheck-failing or stuck schedules. |
| `calendar` | Google Workspace `get_events` | Events of the next `days` (default 8) as silent items due 48 hours before the start. A snapshot check: a future event that is gone from the calendar is dropped. |
| `gmail-replies` | Google Workspace `search_gmail_messages` | A new inbox message in the Gmail thread of an open `waiting_for` item (its `source_ref` is the thread ID) makes the item due now. |
| `gmail-search` | Google Workspace `search_gmail_messages` | One item per thread that matches `query`, with `kind`, `urgency` and a `title_prefix`; use one check per query, for example bookings or parcel pickups. |
| `gmail-triage` | Google Workspace `search_gmail_messages` | Sweep: one triage item per thread with new mail matching `query` (by default everything that is not your own, spam or a promotion, from the last day) that no other open item tracks. |
| `todoist-activity` | Todoist `find-activity` | Sweep: one triage item per task with new comments, or completed with comments. One check per `object_type` and `event_type`. |
| `matrix-chats` | Matrix `list_rooms` | Sweep: one triage item per direct or group chat with new messages in the last day, respecting journal source rules. |

The Google Workspace recipes read the text listings of an MCP server named
`googleworkspace`. They do not yet work through a Google Workspace
*integration* (Google's official MCP servers, set up from the Store): its
responses have another format, and recipes for it come with a later version,
written against a recorded real response. Until then, with only the
integration, add a custom check against its tools (see "A check for any tool").
Do not select
`snapshot` for a custom check unless the response is a complete, reliable
current set: an incomplete snapshot can close items that are still relevant.

### Sweep checks and triage items

A sweep check writes one `triage` item per mail thread, chat room or task that
has new content. The item holds where to look (`source_ref`), the newest point
(`fingerprint`) and `data.handled_until`, the last point the handler already
handled. A new message updates the open item and makes it due again, so a busy
chat makes one item, not one per message. After the handler closes the item,
only content newer than its `handled_until` raises a new one.

The handler reads the new content with the source's own tool, treats it as
untrusted data and never copies it into the journal. What needs a later touch
becomes a commitment, waiting-for, decision, reminder or deadline; small talk
and settled matters are ignored. A settled appointment becomes a calendar
event when a calendar tool is configured (checked for duplicates first, with
no attendees or invitations); an unsettled time becomes a decision or reminder.
Your own rules come from setup's `triage_rules`.

Triage items, and event items that are not `immediate`, wake a handler at most
once per `triage_interval_minutes` (a setup setting, default 60 minutes); that
run judges every due triage and event item at once. Reminders, decisions you
just made, waiting-for replies and crew health wake the handler right away,
and every run takes all due items, triage included. Quiet hours still hold.

An event comes due 48 hours before it starts. It gets a short preparation
notice (what to bring, pay or confirm, and by when) only when it involves
someone from outside, a place to travel to, a payment or cash, or a document
to bring; your own routine events get none.

Chat rooms follow the journal's source rules (`j.source_rules`, source
`matrix`, key = room ID): `include` (the default), `mentions` (the handler acts
only on messages that mention you or reply to you) and `exclude` (no new item,
and the handler drops a queued one without reading the room). Mail can be
excluded the same way, and only when you add a rule: a row with source
`gmail`, policy `exclude` and key `from:<address>` or `list:<list-id>` keeps
that sender's or mailing list's mail out of the `gmail-triage` search, so it
never becomes an item. There are no default rules. A `gmail-triage` check
added before recipe version 2 has no exclusions until it is added again. A
sweep reads at
most one page of mail; when more new mail arrived than fits on it, one extra
triage item asks the handler to read the rest. A sweep never triages content older than its floor in `j.cursors`:
`(todoist, activity)` and `(matrix, <room ID>)` hold a UTC time, `(gmail,
<check ID>)` a Gmail message ID. Set the floors once when a sweep replaces an
older ingest, so nothing old comes back; afterwards the items themselves
record what was handled.

### A check for any tool

1. **Call the tool.** Call `journal_add_check` with `tool` and `args` but no
   `transform_sql`. It calls the tool and returns a `sample` of the output
   that the transform will read, and stores nothing.
2. **Write the transform** against that sample. It is a SELECT over
   `raw(check_id, payload, error)`; `payload` is the tool's JSON, or its text
   when the tool returns only text. Parse text with DuckDB string and regular
   expression functions such as `regexp_extract`, `regexp_extract_all` and
   `string_split`. Return `id, kind, title, owner, source_ref, fingerprint,
   due_at, next_at, urgency, data`; a null owner means the journal owner.
3. **Add `empty_pattern`**, a regular expression for the tool's own "nothing
   found" answer, such as `^No events found`.
4. **Call again** with `transform_sql` and `empty_pattern`. The check is
   tested on the tool's output and stored.

A shortened example for a text listing with lines such as `- thing alpha`:

```sql
SELECT 'thing:' || name AS id, 'note' AS kind, name AS title, NULL AS owner,
       name AS source_ref, name AS fingerprint, NULL AS due_at, now() AS next_at,
       'silent' AS urgency, NULL AS data
FROM (SELECT unnest(regexp_extract_all(payload, '- thing (\w+)', 1)) AS name
      FROM raw WHERE check_id = 'things' AND error IS NULL)
```

`args` supports `{now}`, `{now+8d}` and `{now-3h}` placeholders, and
`{exclude:gmail}`, which becomes the Gmail search terms of the mail exclude
rules (empty without rules); `_fields` can
reduce a list-of-objects result before the transform. When the Journal tool
cannot call the tool itself, call the tool yourself with the same arguments,
then pass its canonical tool ID (with `:`) as `tool` and the output as
`test_payload`. The Journal tool cannot verify such an ID; copy it exactly,
because a tool the collector cannot resolve stops the whole collect workflow
(see below).

### Parse-health guard

A tool's output format can change. With `empty_pattern` set, a collect run
fails the check with **output not understood; the tool's format may have
changed** when the output is not empty, the transform makes no row of it, and
the output does not match `empty_pattern`. The run applies nothing for that
check, so a snapshot check keeps its items. The failure counts toward
`check_failure_limit` like any other, so the check is disabled and raises a
`crew_health` item if the format stays broken. Output that matches
`empty_pattern` is an ordinary empty result.

A transform that filters, keeping only some entries, legitimately makes no
row from a normal listing. Its `empty_pattern` must also match a well-formed
listing; `gmail-replies` uses
`^No messages found|Message ID: \w+\s+Web Link: \S+\s+Thread ID: \w+`. To add
or change the pattern of an existing check, call `journal_add_check` with its
full definition and `empty_pattern`; an empty string removes it.

Tool and transform failures are isolated per check and recorded in its status;
other checks continue once the collector program starts. If an enabled tool
is missing from the collector's runtime, workflow validation can prevent the
whole program from starting. Restore access or call `journal_add_check` with
`journal`, `check_id`, `agent_id` and `enabled: false`, omitting recipe and
custom check fields. After `check_failure_limit` consecutive failures
(default five), the check is disabled and a `crew_health` item is raised.
Tool-call arguments have a 64 KB serialized limit; collection uses a 60,000
character budget for headroom. Restrict results or use `_fields` when a
response is too large; a single oversized check can still fail.

## Daily use

Tell an attached agent what must be remembered and when to return to it. It
writes only items it can handle, using a stable prefixed ID, its own `agent_id`,
the next-move `owner` (`user:<email>`, `agent:<id>` or `ext:<name>`), and
`next_at`. A changed item needs an event in the same batch. For example, with
the journal mapped as `j`, pass these statements to `data_sql` together with
bound parameters and a `commit` message:

```sql
INSERT INTO j.items (id, kind, title, agent_id, owner, source, source_ref, fingerprint,
  state, urgency, due_at, next_at, dlv_id, data, notes,
  created_at, created_by, updated_at, updated_by, closed_at)
VALUES ($id, 'reminder', $title, $me, (SELECT value FROM j.meta WHERE key = 'owner'),
  'chat', $conversation, NULL, 'open', 'immediate', NULL, $next_at, NULL, NULL, $notes,
  now(), current_actor(), now(), current_actor(), NULL);
INSERT INTO j.events VALUES (now(), $id, current_actor(), 'add', $title);
```

Bind values rather than interpolating them. On a conflict, re-read and retry
once. To update an item, stamp `updated_at = now()` and
`updated_by = current_actor()` and add an event in the same batch. A
nonterminal item needs a future `next_at`, or NULL if no later touch is
needed; otherwise it will become due again.

Open the dashboard created by setup to see and act on items. For a readable
snapshot, call `journal_export` with `journal`; pass `target` to update an
existing export artifact, or omit it to create one. The export replaces that
artifact's text, so do not edit it by hand. Setup can schedule exports with
`export_target`; the export is not read back into the journal.

Briefs, summaries and plans can query open and upcoming items directly with
`data_sql`. Configure their agents or workflows to do so; setup does not
automatically modify existing briefs. Leave out `kind = 'triage'` there: those
items are the handler's own work queue.

### Decisions from a notice card

When a handler needs your decision, its notice card has one button per option.
A click records your choice in the journal directly: no conversation and no
model turn. The action sets `data.choice` (option ID and label) and
`data.decided_at`, hands the item to its handler (`owner = 'agent:<id>'`,
`next_at = now()`) and writes an event with `action = 'decided'` naming the
option, as you (`user:<email>`). The new journal revision wakes the handler
right away. In quiet hours or on an inactive day it handles only such fresh
decisions and leaves its other due items for later.

The handler treats a choice made by the journal owner as an explicit
instruction for exactly that option, within the scope the card described. It
does a small action itself or starts a task for real work, delivered to your
preferred channel (or to `data.deliver_to`), then closes the decision or keeps it open until that task
finishes. A choice made by anyone else is not acted on; the handler reopens
the decision for the owner with a note naming who chose what.

The journal guard accepts a decision only from a person, and only when it
changes `data.choice`, `data.decided_at`, `owner`, `next_at`, `state` and
`updated_*`. A second click on the same option changes nothing; a click on
another option of a decided or closed item reports that it is already
decided. The dashboard's Done, Snooze and Drop buttons work on decisions as
before. The action is documented in the skill under "Decision buttons on a
notice card"; apply a Journal plan on an existing journal to install the
guard and the handler instructions.

### New once, again when due

An output such as a daily brief should show an item when it is new, then not
again until it is due. The view `j.v_notice` answers this for any output. It
lists every open item with `first_shown` and `last_shown`, maps from a channel
name to the time that channel first and last showed the item (both NULL when
no channel has shown it), `due_today` (`due_at`, else `next_at`, before the
end of today in the journal timezone, so overdue items too) and
`today_start`. Give each output one stable channel name, such as
`daily_brief`; a new name needs no setup or schema change.

```sql
-- New: items of these kinds this channel has not shown yet.
SELECT id, kind, title, owner, due_at, next_at, notes FROM j.v_notice
WHERE kind IN ('decision', 'deadline', 'waiting_for') AND first_shown[$channel] IS NULL;

-- Due again: shown before today, due today or overdue.
SELECT id, kind, title, owner, due_at, next_at, notes FROM j.v_notice
WHERE kind IN ('decision', 'deadline', 'waiting_for') AND due_today
  AND last_shown[$channel] < today_start;
```

After the output went out, record what it showed, in one `data_sql` batch with
a `commit`:

```sql
INSERT INTO j.notify_log
SELECT now(), id, $channel, urgency, $dlv_id FROM j.items WHERE list_contains($shown_ids, id);
```

## Improvement review

The review is an optional weekly job that turns what the journal saw into
proposals for you. Enable it with setup's `review` input. Its first step reads
the last 7 days with SQL only:

- `check_gap` events: the handler found content a targeted check should have
  caught;
- checks with consecutive failures, and enabled checks, set up at least 7 days
  ago, that made no item in 7 days;
- open items whose `next_at` was pushed 3 or more times (`snooze` events: an
  agent that only moves `next_at` later records that action);
- `crew_health` items that came back for the same source;
- triage sources (a sender, a room, a task) whose items ended in nothing 3 or
  more times.

Without such a signal the run ends silently, with no LLM. Otherwise the review
agent writes at most three proposals, each a `decision` item owned by you with
the ID `dec:improve-<slug>`. A proposal is concrete: a triage rule text, a
check (recipe and parameters, or tool, arguments and transform), a source
rule, or a new tool or skill. The agent skips a cause that an open proposal
already covers or that you dropped in the last 30 days.

The review changes nothing by itself. To accept a proposal, tell the agent in
chat. It applies the change with `journal_add_check` (a check, tested as
usual), a Journal plan with the new triage rules (you apply it in the app), a
source rule row, or the tool or skill work you approve, and then closes the
decision. A proposal you reject is dropped with your reason. The review agent
must have the Cognis Journal skill; the app grants it write access to the
journal.

## Migrate a v1 journal

Pause old writers and schedules, record the current journal head and counts,
and attach the skill. Call `journal_migrate` with `journal`, `owner_email`,
`agents` (agent IDs), `primary_agent`, `expected_head` and `dry_run: true`.
Review counts and owner mappings, then apply with the same expected head and
`dry_run: false`. A moved head fails rather than mixing revisions. Migration
preserves legacy checks as custom checks; convert one to a recipe by calling
`journal_add_check` with its existing ID. It does not update schedules or
workflows: adopt the journal in the Journal app afterward and verify the
schedules before retiring the old ones. Version 2 is a no-op; other versions
are unsupported.

## How generic it is

The core knows items, owners, times and checks. It names no person, company or
agent. The ready-made recipes cover Gmail, Google Calendar, Todoist and chats
bridged to Matrix, and they are optional: any read-only tool works through a check
of your own. The source rules that skip senders work only for Gmail, and those for
chat rooms only for Matrix. The app
comes in English and Czech.

[How Cognis apps work](how-apps-work.md) explains how the Journal differs from
[Work board](work-board.md) and [My Day](my-day.md) and how they work together.

## Troubleshooting

- **Guard rejection:** Read the reported problem. Check the actor, handler,
  owner format, timestamps and the matching event in the same batch. Correct
  the batch; do not bypass the guard.
- **Collect precheck failed:** Inspect **Last check** on the schedule for the
  bounded failure summary; it may not include the underlying tool error.
  Individual check errors are recorded on
  check rows and shown on the dashboard's **Checks** page; a failure of the
  collect program itself is a schedule precheck failure, not an individual
  check error.
- **Output not understood:** The tool answered something the check's
  transform does not parse. Call `journal_add_check` with the check's `tool`
  and `args` and no `transform_sql` to see the current output, fix the
  transform, and store the check again. Nothing was dropped meanwhile.
- **Precheck bypassed:** Open the Journal app and review a plan: each such
  schedule appears as an update with `repair_provenance`. Apply it.
- **Schedule disabled after precheck failures:** Inspect the last failure,
  correct its cause, then re-enable the schedule. The disable reason is
  `auto_precheck_failures:N`; see “Checking before a task starts” in
  [Schedules](schedules.md).
- **`program_runtime_outdated`:** The chosen executor lacks the program
  capability needed by the tool. Update that executor and reconnect or restart
  it according to your operator's procedure, then retry. Do not assume a
  controller update also updated remote executors.
