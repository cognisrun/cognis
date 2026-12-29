---
name: Cognis Work Board
description: Set up and maintain a Work board for a person or team in any field, one board of what needs them across their mail, records, calendar and other sources. Covers what to ask, how to write and test a collector per source, the first full sweep and later tuning.
tags:
  - cognis
  - packages
  - work-board
linked_tool_ids:
  - builtin:data_sql
  - builtin:package_list
  - builtin:package_get
  - builtin:package_plan
  - builtin:package_apply
  - builtin:skill_write
  - builtin:deliverable_action_run
---
# Work board: from a need to a board that works

A Work board (package `cognis.work-board`) gathers what needs a person from the
places they work in. The package knows no company, system or field. You bring
those: which sources, what counts as an item, and what is the person's move.

Follow the steps in order. Two references go with them:

- `setup.md`, an asset of this skill (also `agent_brief` in `package_get`),
  explains every setting. Look settings up there; do not read it as a path. The
  path of each asset is in the result of `skill_load`.
- The `cognis-packages` skill holds the mechanics of plan, apply, approval and
  health. Load it before step 6.

## 1. Ask the person

Ask once, in one message, and offer the default. Skip what you already know.

1. What do you do, and which kinds of things land on you?
2. Where do they live: mail, chat, a spreadsheet, a records system, a calendar?
   Start with the two or three that matter most; more can come later.
3. What counts as yours, and under which names or addresses do you appear
   there? Shared mailboxes and team names are not the person.
4. Who else is involved: who asks, who do you wait for, who will see the board?
   Everyone in the board's project does.
5. What may run without asking? Default: nothing. The board asks first.
6. What must stay out: private messages, some people, some folders? Default:
   private and personal items never reach the board. Only the collectors keep
   that promise; the board itself cannot tell what is private.
7. Which days and hours do you work, when does your day start, and in which
   time zone? Default: Monday to Friday, 08:00 to 18:00, with the morning
   sweep at 08:30. The board is ready 10 to 30 minutes later. The morning sweep
   runs Monday to Friday only; on other working days quick reads still run, and
   the person or you can ask for a full sweep.

Also settle which agent reads the sources (the board agent, normally you) and
in which project the board lives. The board agent cannot be changed later, and
it alone needs access to every source.

## 2. Look at each source

Open each source with your tools, read-only, before you choose any setting.
Write down:

- **What it returns:** which fields say who, what state, and when.
- **How far back,** and in what order; how many results per page.
- **Whether you can read everything that is open.** Compare a total the source
  states with the rows you received; they can differ.
- **What it cannot tell.** For example a mailbox does not know that a question
  was answered by phone, and an account an agent also uses cannot prove who
  did something.

A source the board agent cannot read today cannot be a source, nor can one whose
private items you cannot tell apart. Say so and go on with the others.

## 3. Choose the vocabulary

- **Preset.** `general` fits most office and household work: requests,
  approvals, commitments, conversations, meetings, documents. `engineering` is
  for software teams. The files in this skill's `presets/` list each kind with
  its statuses and what each status means.
- **Own kinds** (`kinds`) only for work no preset kind describes, such as a
  permit or a repair. Give each a family, two to five statuses, the lane of
  each status, and one line on the evidence the status needs. A `needs_you`
  status also needs a `reason`, or its items show under Watch. A preset and own
  kinds can be combined.
- **Lanes** are the board's columns: `needs_you` (the person's move),
  `waiting` (someone else's), `watch` (good to know), `done` (closed). Map the
  source's own states to a kind's statuses and write the mapping down; the
  collector needs it.
- **Areas** (`areas`) group items by theme, at most six. Leave them out at
  first: the preset brings its own.

Show the person the mapping in two or three examples of theirs ("an unanswered
request from a colleague shows under Needs you") and correct it now.

## 4. Give each source a collector

A collector turns a source into rows of the board. Choose per source:

- `skill`: a short skill the board agent follows. The usual choice, and the
  only one for mail, chats and calendars.
- `program`: one read-only tool whose result an SQL `SELECT` can turn into
  rows. No model, so it is cheap and exact; good for structured lists.
- `feed`: a data artifact of the same project that already has the rows.
  Its rows are copied as they are, so use it only when it already leaves out
  everything the person wants kept off the board.

Use an existing skill when one reads the source; add what the board needs to a
skill of its own, one per source, with `skill_write`. See **How to write a
collector** below. The board agent must be allowed to use the skill.

## 5. Try each collector before the board exists

Try each collector skill in a fresh conversation as the board agent. A delegate
will do only when it has the same tools and sees the same accounts, folders and
records. Give it nothing but the skill's ID, the vocabulary of its kinds, the
source's `scope`, `key_rule` and `key_prefix`, the `owners`, and this task: "Do
a full read. Return the rows as a table, plus how many results the source holds,
how many you received, and how many you left out and why. Leave private items out
of the table too and only count them. Write nothing anywhere."

Do not help it. Then check against the source yourself:

- Is the number of open items the same as in the source?
- Are the keys right, and does a second read give the same ones?
- Is every status backed by something the agent saw?
- Is nothing private in the rows, and nothing old that nobody waits for?

Fix the skill, not the answer, and try again with another fresh agent until
the counts match. When you cannot start another agent, do the read yourself
from the skill text alone and tell the person that nobody else tried it. For a
`program` source run "Test transform" from `setup.md` instead.

## 6. Set up, sweep, and correct it with the person

1. Write the config. A small one is enough:

   ```json
   {
     "agent": "<board agent>", "timezone": "Europe/Paris", "morning_sweep": "08:30",
     "working_hours": {"days": [1, 2, 3, 4, 5], "start": "08:00", "end": "18:00"},
     "presets": ["general"],
     "owners": ["alice@example.com"],
     "sources": [
       {"id": "mail", "label": "Mail", "system": "mail", "agent": "<board agent>",
        "collect": {"kind": "skill", "ref": "<skill ID>"},
        "kinds": ["request", "approval"],
        "key_rule": "mail:<thread ID>",
        "scope": "every conversation, also archived, that awaits an answer from the person or from someone else"}
     ],
     "curation": {"criteria": "<what is the person's move, in their words>"}
   }
   ```

   `owners` holds the person's own names in the sources, never a team's. What
   must stay private belongs in the collectors, not in `criteria` or `scope`:
   everyone in the project can read the settings. The
   `scope` says what a full read covers; the board closes the source's open
   items a full read did not find. So a full read must find everything still
   open, however old, also what waits on someone else. When it cannot (only
   recent messages, say), set `retire_unseen` to false for that source, or open
   work closes by itself.
   A calendar is a source with `"kinds": ["calendar"]`; the board shows its
   events of the next 7 days.
2. Plan with `package_plan` for the board's project and show the person what it
   creates: the board, its data and its schedules. Apply when they agree. If
   the plan or health says the schedules need the owner's approval, ask for it
   now; until then nothing runs.
3. Ask for the first full sweep: `deliverable_action_run` with
   `{"deliverable_id": "<board document>", "action": "sweep_now"}`. The board
   document (`dlv_…`) and the ledger (`art_…`) are in the results of
   `package_apply`. The action only leaves a request: a task named "Work board:
   quick sweep" picks it up within five minutes and then takes 5 to 15 minutes.
   It reads the sources, then judges the items. Until
   it ends the items are there but in no order yet. A completed task does not
   prove a complete read; step 4 does.
   The person may have to approve this call; say so before you make it. If
   nobody answers in time, tell them the sweep was not confirmed and ask again.
   If the task fails, read its result and `SELECT * FROM w.sweep_request`. A
   request that is still there without a `problem` runs once more by itself.
   Otherwise fix the cause and run `sweep_now` again instead of retrying the
   task; a new sweep adds nothing twice.
4. Check it in the ledger: `data_sql` with `sources` `{"w": "<ledger>"}` and one
   query per call:

   ```sql
   SELECT * FROM w.source_health;   -- a row per configured source: ok_at set, gap_since NULL, partial and paging false
   SELECT s.mode, s.finished_at, s.coverage, s.partial, s.gaps, c.items AS judged
     FROM w.sweeps s LEFT JOIN w.curations c USING (sweep_id) ORDER BY s.started_at DESC LIMIT 5;
   SELECT l.source, l.kind, l.state, i.lane, count(*) FROM w.links l JOIN w.items i ON i.id = l.item_id
     JOIN w.lane_map m ON m.kind = l.kind AND m.status = l.state WHERE m.lane <> 'done' GROUP BY ALL;
   SELECT calendar, id, title, starts_at FROM w.events ORDER BY ALL;  -- calendar sources
   SELECT bucket, rank, reason, why, next_step, title FROM w.board_focus ORDER BY rank;
   ```

   The sweep with mode `full` must be finished with every source in its
   `coverage`, and `judged` must be set when it found items. A source with
   `paging` true is not finished: later sweeps go on with it. For a `gap_since`,
   fix the cause and sweep again. The items of each source must equal the rows
   of step 5 (a calendar's events are in `w.events`, not among the items). Then
   call `package_get` with the `package_id` and `configuration_id`: its health
   must be `ok`. On a day the person does not work, Today usually has no top
   three; it shows the same items under their area.
5. Open the board with the person. Ask what is missing, what should not be
   there, and whether the top three are really the top three. Something missing
   or extra is the collector's to fix, a wrong lane the mapping's, a wrong
   order `curation.criteria`'s. Change that, then sweep again.
   Something private is different: another sweep does not erase it. Tell the
   person at once, pause the board's schedules and make sure no sweep is still
   running. Agree how to remove the data and fix the collector before you go on.

Report what the board reads, what it cannot see, and when it runs. Do not call
it ready before a full sweep has read every source completely.

## 7. After that

- **Health:** read `package_get` and `w.source_health` when the person says
  something is missing, and after each change. A source with `gap_since` could
  not be read; its items stay as they were.
- **Cheaper reading:** `quick_reading_profile_id` (and, after a trial,
  `full_reading_profile_id`) runs only the collecting steps with
  another of the board agent's profiles; judging and the recap keep the agent's
  own. Try one full read with that profile first and compare it with the board,
  as `setup.md` says.
- **A full read that misses many items at once** closes none of them until the
  next full read agrees (`many_missing` in `w.sweeps.checks`). Look at what the
  collector skipped before that read runs: usually a page or a date limit.
- **Another source:** steps 2 to 5 for it, then plan the same setup
  (`configuration_id`) with the source added.
- **Changing a collector:** keep its keys. New keys make every item new and
  close the old ones.
- **Updates:** update the package, then plan the setup again; `cognis-packages`
  says when the person must agree first.
- **Tuning:** the person's corrections are data. Read what they moved,
  reprioritised, dropped or reopened (`w.prefs`, `w.log`) from time to time.
  When the same correction comes back, propose one sentence for
  `curation.criteria` or for the collector, and change it when they agree.

# How to write a collector

A sweep loads the skill in a fresh session. It gives the agent the source's
settings (`scope`, `key_rule`, `pages`), the vocabulary, and `since` for a
quick read. It also says how to write the rows. The skill has to say everything
else: where to look, what counts, and how the source's facts become a row.

Answer these in the skill, in this order:

1. **Where.** The exact place and how to open it: the tool or command that worked
   for you, the query, folder or sheet. Read-only.
2. **What counts as an item,** and what does not. Be precise: "a row whose
   Status is New or In progress", "a conversation whose last message asks the
   person something". Without this a reader picks up every old line it finds.
   Name an age limit when old entries stay open for ever.
3. **What a full read covers,** and how to know you reached the end: how to
   page, and which total to compare. Count the rows you received, not the
   total the search reports. The board closes whatever a complete read did not
   find, so a partial read reported as complete closes real work. Two cases:
   - stopped at the page limit with more to read: report success and the cursor
     to continue from; the next sweep goes on, and nothing closes until the end;
   - could not read a part, or the counts do not add up: report the source as
     failed, with the reason, and write no rows for it. Its items stay as they
     were.
4. **The key.** One stable ID per piece of work, best the source's own. It must
   survive rewording, renaming, moving and sorting, so never build it from a
   title, a row number or a date that can change. When the source has no ID,
   first look for the same work among this source's keys on the board
   (`w.links`) and reuse its key; only then make one, by a rule you write down.
   Two sources of one system need different `key_prefix`es.
5. **Kind and status.** A table from the source's states to the board's, with
   the evidence for each. A state you could not read is `unknown`. Never infer
   it from age, tone or silence.
6. **Who.** `owner` and `waiting_on` as the source's own IDs. When several
   people or an agent share an account, its name does not prove who acted: say
   that it is unknown.
7. **When.** The time the thing itself changed or was sent, as its page or
   record states it. The time a search index or an export shows is a different
   one. No time in the source means NULL, not today. When the source has only one
   time, it is `updated_at`; `last_activity_at` stays NULL.
8. **What to leave out,** before you write any row: private items and what the
   person named in step 1, also in titles, attendees, labels and `attrs`. Staged
   rows are already on record. Never copy a message body; one line in your own
   words is enough.
9. **Facts for `attrs`:** what the board groups or decides by, as the source
   states it, such as its own column or stage (`board_status`), a site or an
   amount. Keep it small.

When you leave something out because another source has it, make sure the board
really holds it: look it up in `w.links`. If it is not there, collect it.

An example, for a shared spreadsheet of requests:

```markdown
Read the sheet "Requests" of file <ID> with <tool>. Change nothing.
Item: a row with Status New, In progress or Waiting. Skip Done, Cancelled and
rows without a Requester.
Full read: all rows to the last filled one. Compare your row count with the
sheet's used range; if they differ, report the source as failed.
Key: `requests:<value in column ID>`. Never the row number.
Kind `sheet_request`, our own, since the sheet cannot show who answered last.
New or In progress with the person in "Assigned to" -> open; Waiting with a
name in "Waiting for" -> waiting; anything else -> unknown.
owner = Requester. waiting_on = the name in "Assigned to" when Status is New or
In progress, else the name in "Waiting for"; NULL when that is empty.
updated_at = column Changed; due_at = column Needed by; attrs.board_status =
Status.
Leave out rows marked Confidential; report only how many.
Summary: one line in your own words.
```
