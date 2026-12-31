# Work board settings

The path from a person's need to a working board is the `cognis-work-board` skill: load it first. This file is its reference. It explains each setting, the stage a collector writes and what a sweep does with it.

Work board is a project app: set it up in the project whose work it tracks. Any data, record-keeping or communication system can be a source. The board knows nothing about a system or a domain beyond what its presets and its setup say. A setup creates the sweep, interpret and apply schedules under the board agent, and one act schedule per target under that target's agent, so ask the person first.

- [Agents and hours](#agents-and-hours)
- [Vocabulary](#vocabulary): `presets`, `kinds`, `lanes`, `areas`
- [Sources](#sources): identity and keys, skill, program and feed collectors, actions
- [Whose move it is](#whose-move-it-is): `owners`, `owner_statuses`
- [Curation](#curation), [Signals](#signals) and [Priorities](#priorities)
- [Targets](#targets), [Authorization](#authorization), [Pipelines](#pipelines)
- [Recap](#recap)
- [Calendar, quick input and My Day](#calendar-quick-input-and-my-day)
- [The stage](#the-stage), [Merging and closing](#merging-and-closing), [Seeding the board](#seeding-the-board), [Notes](#notes)

## Agents and hours

- `agent`: the board agent. It is the only agent that reads sources and collects into the ledger. It cannot be changed later.
- `quick_reading_profile_id` and `full_reading_profile_id` (default none): two of the board agent's profiles for reading skill sources, one for quick reads (what changed) and one for full reads (all open items). Each left empty means the agent's own setting. Reading only collects; judging the items (curation) and writing the recap need judgement and always keep the agent's own setting. The quick profile also reads the threads of items that need more context.
  - Quick reads run most often and close nothing, so a cheaper profile saves the most there at the least risk. A full read can close items it does not find: keep the agent's own setting for it until a trial shows that the cheaper profile finds everything. A sweep that reads at least one source in full uses the profile for full reads for all its sources.
  - The trial: with the cheaper profile, read each source in full with its skill, write nothing to the ledger, and compare the keys and statuses with the board's open items of that source. A profile can be reliable for one kind of source and not for another, so try every source. When it misses items, make the source's `scope`, `key_rule` or skill clearer and try again.
  - If a profile is deleted or turned off later, the agent's own setting is used and the app's health says so.
- `workers`: up to 4 agents that may start work from the board (default the board agent). `workflows` (`review`, `reply`, `implement`) names the workflows they use.
- `timezone`: the setup's time zone, for every hour below.
- `morning_sweep` (default `08:30`): when the full sweep runs on weekdays. The day's curation and the recap are ready 10 to 30 minutes later.
- `working_hours` (default Monday to Friday, 08:00 to 18:00): when quick sweeps read skill sources. Program and feed sources keep their pace outside them.

## Vocabulary

Every item has a kind and a status. A kind belongs to a family; a pair of kind and status has a lane.

- **Families:** `task`, `request`, `commitment`, `thread`, `meeting`, `signal`, `document`, `update`.
- **Lanes:** `needs_you`, `waiting`, `watch`, `done` (closes the item).

Later entries win: presets in their order, then `kinds`, then `lanes`. Kinds and statuses are lowercase identifiers. Changing `presets`, `kinds`, `lanes` or `areas` moves and reclassifies existing items at the next sweep. Once the board is set up, read what it knows with `SELECT kind, status, lane, definition FROM w.lane_map`, `w.kind_defs`, `w.area_defs` and `w.source_verbs`; before that, read the files in `presets/`.

**`presets`**: `engineering` (code changes, review requests, reported problems, asks, monitoring signals, releases, meetings) or `general` (requests, approvals, commitments, threads, meetings, documents, notifications). Each brings kinds, statuses with lane, label, severity and definition, link roles, attributes, areas and source actions. A setup without a preset knows only the kinds it declares.

**`kinds`**: own kinds, or a change of a preset's kind.

| Field | Meaning |
|---|---|
| `kind`, `family` | required |
| `label`, `icon` | how it shows |
| `statuses` | `{status, lane, label?, severity?, definition?, reason?, cleanup?, icon?, tint?}` each |
| `verbs` | what a row offers to start: `review`, `reply`, `implement`, `plan`, `investigate`, `follow_up`, `track`, `explain`. The first two show as buttons. Without them a kind offers its family's. **Something else…** follows them on every item by itself. |
| `evidence` | what a collector reads first; it comes before the statuses in its instructions |
| `person_is` | `owner` for the person's own items, `waiting_on` for requests of them. With `owners` set, a skill source's batch that swaps the two on an open item is refused, with how to fix it. A program source's rows are never refused for it. |

About statuses:

- `definition` is one line on what the status means and the evidence it needs. Give every added status one: the sweep puts it into the collecting agent's instructions.
- `reason` (`requested_of_me`, `assigned_to_me`, `asked_me`, `my_item_blocked`, `ready`, `due`, `decision_pending`, `high_severity_signal`, `chase` or `unreadable`) says why the status needs the person. A `needs_you` status without a reason shows under Watch.
- `cleanup: true` marks old work. It shows under cleanup unless the person set its priority, it is a signal or it is due within two days.
- Every kind also has `unknown` in lane `watch`, for a status the collector cannot read. A setup may move it to another lane but not to `done`.

A source may list only known kinds (and `calendar` for a calendar source); the setup is refused otherwise, with the known kinds named.

**`lanes`**: `{kind, status, lane, …}` adds one pair or overrides it, with the same fields as a status above. An override without a `definition` keeps the earlier one's. A pair whose kind has no family is refused.

**`areas`**: where items show, `{id, label, match, presentation?, lanes?, sort?, group_by?, today?}`, at most 6. The first area whose `match` an item meets holds it; anything unmatched is in Other. Without `areas` the presets' areas apply, else a Signals area and one area per source.

- `match` combines `families`, `kinds`, `systems` (the origin's), `link_systems` (any link's), `labels_any`, `owners` and `waiting_on` (`me` means `owners`, `agent` the board agent and workers). Empty fields match everything, but a match with every field empty is refused.
- Every area is on the Areas page, chosen from its menu; `presentation: page` puts it before the `tab` ones there.
- `lanes` are the lanes the area lists. `sort` takes up to three columns; `dir: desc` puts the highest severity or priority and the latest time first.
- `group_by` names up to two `attrs` keys whose values group the area's rows into units the person acts on, such as one signal seen in many places.
- `today` says what Today shows of the area: `all` (default), `high_collapsed` only what is of high severity or of high or urgent priority, with signals beyond the top ones in one line, or `none`. What the person gave a priority, a place or a day shows whatever this says.

## Sources

One entry per source in `sources`, at most 16. Every source's `agent` must be the board agent; the plan refuses any other.

### Identity, scope and keys

- `id`, `label`, `system`: the source's own ID, its name for people and the system it reads.
- `kinds`: the kinds it collects, or `["calendar"]`.
- `scope`: one line on what a complete read covers, for example "direct chats and mentions only". The collector reads exactly that, and a scope read in full counts as a complete read.
- `key_prefix` (default `<system>:`): every key of the source starts with it; the merge refuses a row whose key does not. No source's prefix may start another's, so two sources of one system each need their own.
- `key_rule`: a short description of how a key is built, for example `<prefix><project>#<number>`. The sweep gives it to the collecting agent.
- `retire_unseen` (default true): a complete full read closes the source's open items it did not find, so it must find every open item in scope, however old. Turn it off when it cannot, for example for a source read only for recent messages; items then do not close for being absent, only when the collector reports a finished status (updates still expire). A read that misses many at once closes nothing yet, see [Merging and closing](#merging-and-closing).
- `icon`: a named icon of the board's set (`mail`, `message`, `note`, …). Without one the row shows the source's initial.
- `image`: the service's own icon as an image file of the person's (PNG, JPEG or WebP); it wins over `icon`. Fetch it once from the source's own domain, save it in this project, show it to the person and put its ID here. The board never loads an image from the web.

Every source also accepts keys that start with `manual:`, for an item someone entered by hand before the source had real keys. Such a key stays with its source. Never use `manual:` for rows a sweep collects.

### How often a source is read

- `delta_minutes` (default 30): how often a quick sweep reads it. Skill sources need the agent, so they are read at most every 30 minutes and only in working hours; 60 reads them hourly. A source that fell behind is read once at the next sweep, not once for every read it missed. Full sweeps read every source, which counts as a read.
- `pages` (default 10, up to 50): the pages one sweep reads of a skill source. It wins over any page or result limit the collector skill names. A source stopped at its limit counts as read: its `w.stage_status` row has `ok` true and its cursor goes to `w.stage_cursors`. What it read merges, the source shows as partial, and the next sweep continues from the cursor (`w.cursors`). When you change what the source reads (`kinds`, `scope`, `collect`, keys) before it is done, the read starts again from its first page.

### What a read covers

- **A full read has no date limit**, however old the open items are, unless the source's `scope` or its skill sets one. The day counts under `curation` say how the board judges items; they never limit what is collected. A collector that could not reach everything reports the source as not read completely.
- **Updates** (kinds of the family `update`) are the one exception, because they expire by age: a full or first read takes those of the last `curation.update_expire_days` days, a quick one those since the last read. The sweep gives the collector that time as `updates_since`.
- **A failed source writes no items**, only its `w.stage_status` row with `ok` false and the reason. That includes `manual:` keys and rows copied from the ledger. The merge discards any item rows of a source that failed, so its items stay as they were.
- **What the person did** (`activity`) is asked for in every full sweep that still has days to read, and in no quick one.

### `collect.kind = "skill"`

`ref` is the ID of a skill the board agent loads to read the source. How to write one is in the `cognis-work-board` skill. `cleanup: true` lets the skill tidy the source as it describes; keep it false for a mailbox another workflow still archives.

### `collect.kind = "feed"`

`ref` is a data artifact of the same project with an `items` table of these columns: `key`, `system`, `kind`, `url`, `title`, `summary_md`, `status`, `owner`, `waiting_on`, `due_at`, `priority`, `last_verified_at`. The board reads no others, so a feed cannot give activity times or `attrs`. Every row is copied as it is, so the feed itself must leave out what is private. A feed from another project is a gap of every sweep.

### `collect.kind = "program"`

`ref` is the ID (`builtin:…` or `mcp:…`) of a read-only tool. A skill's own tool (`skill:…`) is refused here; use `collect.kind = "skill"` for it.

- **Arguments.** Each call passes only those of `mode` (`full`, `delta` or `item`), `since` (the last complete read; none for a full sweep) and `key` (for a one-item refresh) that the tool's input schema declares. A null value is left out unless the tool requires the argument.
- **`collect.args`** are fixed arguments merged into every call, for example a filter `{"active": true}`. On a name clash they win.
- **Result.** Without a transform the tool returns `{"rows": [...]}` with the stage fields. With one it may return anything. Either way it must be the whole scope, not the first page of it.
- **`collect.transform`** is one SQL `SELECT` (or `WITH … SELECT`, no `;`, at most 4000 characters) over `result.data`, the tool's whole result as JSON, that yields stage columns by name. `source`, `sweep_id` and a missing `system` are filled in. It runs without a model and sees only `result`, not the ledger.

Example for a tool that returns `{"entries": [{"id": …, "name": …, "state": …, "tags": […]}]}`:

```sql
SELECT 'feed:' || json_extract_string(e, '$.id') AS key, 'notification' AS kind,
       json_extract_string(e, '$.name') AS title,
       CASE WHEN json_extract_string(e, '$.state') IN ('open', 'new') THEN 'new'
            WHEN json_extract_string(e, '$.state') = 'closed' THEN 'cleared' ELSE 'unknown' END AS status,
       CAST(json_extract_string(e, '$.changed') AS TIMESTAMPTZ) AS updated_at,
       e->'tags' AS labels, json_object('name', json_extract_string(e, '$.name')) AS attrs
FROM (SELECT unnest(from_json(data->'entries', '["json"]')) AS e FROM result)
```

Map only confirmed states to a finished status, and anything else to `unknown`: a guess closes the item. Leave private entries out with a `WHERE`.

Use `json_extract_string(x, '$.field')` rather than `x->>'field'` inside expressions. DuckDB's `->>` binds more loosely than `||`, `NOT` and other operators, so `'feed:' || x->>'id'` fails or yields the wrong value.

The presets map known source fields into `attrs` (`SELECT * FROM w.attr_map`). A transform that fails makes the source a gap of that sweep; the others still merge. The log keeps DuckDB's message: `SELECT * FROM w.log WHERE kind = 'gap' ORDER BY "at" DESC LIMIT 5`.

**Test transform.** Before saving a transform, and after a gap, get a sample by calling the tool once with the source's `args`. Then run one read-only `data_sql` call (no `commit`) with `sources` `{"w": "<ledger>"}`, `params` `{"result": "<the sample as JSON text>"}` and this SQL. The wrapper is the sweep's own. Show the person the rows and problems. Before the board exists there is no ledger: omit `sources`, run only the two `WITH` parts and `SELECT * FROM t`, and compare the pairs with the preset yourself.

```sql
WITH result AS (SELECT CAST($result AS JSON) AS data),
     t AS (SELECT * FROM (<transform>) x)
SELECT t.key, t.kind, t.status, m.lane,
       CASE WHEN t.key IS NULL OR t.title IS NULL THEN 'needs key and title'
            WHEN m.lane IS NULL THEN 'unknown kind/status pair' END AS problem
FROM t LEFT JOIN w.lane_map m ON m.kind = t.kind AND m.status = t.status
```

### Actions of a source

`sources[].actions` lists verbs the source's tool can do, `{verb, label?, kinds?}`, for example acknowledge or silence. List only verbs the tool really supports. A preset's `source_actions` give a listed verb its default label and kinds.

The person starts a verb for a whole group on the Areas page (areas with `group_by`); that tap is their approval, unless `authorize` says `never`.

Each source with verbs becomes the target `source:<id>` of the action `source.action` `{verb, keys, params?}`, authorized like any other action. `keys` are links collected from that source, of the verb's kinds. The board agent carries it out with the source's tool, every 15 minutes or when the ledger changes.

### Notes

The person writes private notes in an item's detail. The board's search finds them, and an agent that works on the item gets them as the person's notes. Never copy a note, or its content, into a source, a message, a commit or a document. The guard refuses an action that holds the text of one.

Tell the person once: everyone in the board's project and the agents configured here can read all notes, and the board's data file, which its owner can share by link, keeps edited and deleted notes in its earlier versions.

An agent that works on an item may still quote a note in its own output on the board (a result, the recap, a proposal's title), and anyone the board is shared with can read that, so warn the person before the board is shared outside its project.

## Whose move it is

**`owners`**: the person's own IDs in the sources (user names, emails), never a team's. A team's ID here makes every team request look like the person's.

An item in lane `waiting` whose `owner` is one of `owners` goes to `needs_you` when it is the person's move:

- `waiting_on` is one of `owners`; or
- its `kind/status` is in `owner_statuses`; or
- `waiting_on` is empty and nobody acted on it for `curation.request_reviewer_after_days` working days (reason `chase`).

An own item that waits on a named other person stays in `waiting`, with that person shown. An own item with status `unknown` in `watch` needs the person after as many working days without activity (reason `unreadable`).

**`owner_statuses`**: `kind/status` pairs mapped to `waiting` (for example `task/in_progress`) in which an own item is the person's move even though it names someone in `waiting_on`. Default none.

## Curation

After each full sweep the board agent judges the open items, new or changed first. For each it writes a verdict (`actionable`, `watch`, `waiting`, `cleanup` or `noise`), a rank, a priority and, when two items are the same work, which to merge into. An actionable item also gets a reason, why (one line) and the next step. Today's top and Next up lead the Overview; everything else is grouped and collapsed below.

| `curation.` | Default | Meaning |
|---|---|---|
| `criteria` | the presets' | Free text the agent follows: what is the person's move, what to drop, what to merge, how to order Today's top. Write the person's own here. The reasons stay the board's closed set. |
| `evidence` | none | Where the person keeps their own work (a journal, a todo list, a notes document, by ID or name). The agent reads it for deferrals and for items tracked elsewhere; grant it read access. Without it only journal entries linked to an item count. |
| `top_n` | 3 | Today's top, 1 to 5. |
| `next_up_max` | 7 | Next up, 1 to 12. |
| `stale_days` | 14 | Days without activity after which the criteria call an item stale. |
| `request_reviewer_after_days` | 2 | Working days after which an own item that waits on nobody, or whose status is unreadable, needs the person. |
| `cleanup_after_days` | 30 | Days without activity after which an item in any lane counts as old work: under cleanup in Today, in Backlog on the Board. Not a signal, an item due within two days, or one the person gave a priority or a place. |
| `update_expire_days` | 7 | Days after which an update closes as expired. |
| `budget` | 120 | Items judged per sweep, 10 to 300. |

What the curation cannot do: add items, use an unknown reason, move an item that waits on a named other person out of Waiting, or override the person's own priority and order. A `cleanup` verdict only collapses an item idle for `stale_days`, never a signal or work due within two days. It may defer an item to a date the item names (`defer_until`); the item waits in a Deferred group until then.

Quick sweeps never curate. An item that needs the person but has no judgement of its current state waits in "not sorted yet" until the next full sweep.

The person can mark an item Tracked on the board. The mark holds while the item's kind, status, owner, waiting on and link stay the same; a priority the person sets brings it back.

## Signals

A signal (family `signal`) is the person's move only with the reason `high_severity_signal`. The curation gives it, or the escalation rule does: the signal started (`attrs.started_at`) at high severity within 24 hours, or it escalated within 24 hours. Any other signal has no priority of its own and shows as one line per area with how long it has lasted.

- `signals.promote_only` limits which signals may ever be promoted: `{attribute, values}` (an `attrs` key and the values that count) and/or `labels`. Matching ignores case and either one is enough. Without it every signal may be promoted.
- A sweep sets `attrs.escalated_at` when a signal's severity rises, and keeps it while the severity holds. A signal escalates too when a related one (same group in its area) does.

## Priorities

Every open item has a priority. The person's wins; it is set from the row menu, the `P` key or for a selection, kept in `w.prefs`, and no sweep changes it. Next comes urgent for a signal that is their move, then the curation's. An item without one gets urgent in Today's top, high in Next up, normal for the rest that needs the person or waits on a named person, and low for watch, signals and cleanup.

Today's top and Next up are ordered by the person's own order, then priority, then the curation's rank. Outside the working days of `working_hours` they keep only signals, urgent items and what is due before the next working day.

Read the result with `SELECT bucket, rank, effective_priority, reason, why, next_step, title FROM w.board_focus ORDER BY rank`.

## Targets

A proposal acts on the board itself (target `board`) or in a target of the setup. Each target is `{id, type, label, agent, skill?, tool?, system?}`:

- `type`: `records` (a system whose records the board can create and update), `notes`, `chat` or `mail`.
- `agent`: the board agent or one of `workers`; it acts there. A target agent other than the board agent gets write access to the ledger, to record its results.
- `skill` or `tool` (`builtin:…` or `mcp:…`): how it acts.
- `system`: the source system its results link back to.

The action kinds and the target types each runs in are the board's registry: `SELECT kind, target, type, mode, reason FROM w.action_policy`. There is no journal target yet, so `journal.capture` stays `never`.

## Authorization

`authorize` is a list of rules `{kind, target?, mode}`:

- `auto` runs without asking, `ask` waits for the person's approval in the proposal, `never` does not run.
- A rule for a kind and a target wins over a rule for the kind alone; of two equal rules the later wins; without a rule the board asks.
- Ask the person which kinds may run without asking, and give `auto` only to what is routine for them.
- Never give `auto` to `message.send` unless the person said messages there may go out in their name. Otherwise every message waits in a draft they can edit.
- `pipeline.start` is `never` until the board runs pipelines.

Modes are not the agent's choice. The ledger guard refuses an action whose mode is not the policy's, only a person approves an `ask` action, and every apply step checks the policy again. It stops when the ledger's `targets` or `authorize` differ from the setup's.

## Pipelines

`pipelines` (`{id, label, stages: [{id, kind, …}]}`, kinds `agent`, `gate`, `wait`, `action`) are stored for a later board version. Nothing starts a pipeline yet.

## Recap

The Recap page says what the person did yesterday, last week and last month, short enough to read aloud. It is written after the morning sweep's curation, from recorded facts; a line that claims more than its facts is dropped. Settings (`recap`): `language` (`en` or `cs`, default: the board's), `history_from` (default: the first day of last month) and `agents`; the hour is `morning_sweep` (default 08:30). Without any `activity` it knows only what the board itself recorded: items the person closed, approvals, kept promises and finished agent runs.

**First say which sources hold no chats**: `sources[].conversations: false`, on every source where people do not write to each other in chats (a tracker, a code host, a calendar, documents, mail). A source without it is treated as a chat: its items on the board do not say how many people are in the conversation, so the recap uses none of them, and its collector's acts need `members` of three or more, or a channel named in `activity.spaces`. Until at least one source says false, the recap has nothing to tell.

**Turn on activity per source**: `sources[].activity`, on sources collected by a skill:

- `what`: which acts to read, in the source's own terms, for example "changes I merged, reviews I gave" or "messages I sent in channels and group chats".
- `performer`: `me` only when nobody but the person ever acts under their account there. Otherwise leave `unknown` (the default): when an agent pushes or sends under the person's account, the source cannot tell them apart, and the recap then says "we".
- `parts`: the lists, folders or channels a complete read must cover, when one search does not return them all. A day on which one of them was not reported is partial.
- `spaces`: which of the `parts` are a channel or another shared room of a team. What happens there is work, not a private conversation, however few people are in it, and it needs no `members`. Never list a search, an inbox or anything else that can return one-to-one chats; a name that is not also in `parts` has no effect. Example: `"parts": ["chats", "Platform", "Releases"], "spaces": ["Platform", "Releases"]`. Taking a name out of `spaces` but not out of `parts` says it never was a space: what was recorded from it is judged as a chat at the next sweep, and what then has no three members is removed. Taking it out of both keeps the record.

**What a collector must do.** The full sweep gives a source `activity` (your `what`) and `days`: ranges `[from, to]` of days in the board's time zone, latest first. The skill reads what the person did on those days and writes two tables, together with its items. A backfill is the same request with a longer range; what one sweep does not reach, the next one asks for again.

1. One row per act in `w.act_stage (sweep_id, source, object, verb, "at", performer, title, line, url, members, space, private, response, milestone)`.
   - `object`: the stable ID of the thing acted on, built exactly like the key of that thing as an item. `title`: its title. `url`: https or NULL.
   - `verb`:
     - `finished`: the person's own work landed (merged, closed, signed, delivered), at the time it did, whoever pressed the button. When the person completed someone else's work, it is `finished` too and `line` says whose it was. Someone else's work they only reviewed stays `reviewed`, also after it lands.
     - `reviewed`: read, commented, approved or rejected someone else's work. Approving is reviewing.
     - `decided`: settled a question, for example chose between two proposals or agreed a date.
     - `replied`: answered or sent something. A short answer to a question counts; a short remark that led to nothing gets no row.
     - `progressed`: worked on it without finishing it.
     - `scheduled`: a calendar event.
     An object is recorded once as finished, and once a day for each other verb.
   - `at`: when it happened, as the source says. `line`: one line in the collector's own words on what changed or came of it, never a quote. "Merged." says nothing; leave it NULL then. The recap can state a result only when a `title` or `line` does.
   - `performer`: `agent:<name>` only when the source itself marks that an agent did it, else NULL. Never guess it from the style, the time or the size of the work.
   - `milestone`: true when the source marks the thing as a milestone, an epic or a release, or it closed a larger effort; else NULL. A week's and a month's recap tell these first.
   - Only what the person did, or what was done under their account. Not what others did, and not what they were merely mentioned in.
2. One row per separately read part in `w.act_stage_reads (sweep_id, source, part, from_day, to_day, complete, rows_read, reported, unreachable, reason)`, also when nothing was found.
   - `part`: `all`, or a name from the source's `parts`, for a list, folder or channel that needs its own read; other names are refused. A search that does not return channel posts needs one part for the search and one for each channel.
   - `from_day`, `to_day`: exactly the days covered. When a read ended early, report the days it covered fully as one row and leave the rest out.
   - `complete`: true only when the end of the results was reached. `rows_read`: the distinct results the source returned, counted before leaving any out. `reported`: the source's own total, or NULL when it gives none. When the two differ, the board records the read as partial.
   - `reason`: NULL or one of `latest_only`, `no_access`, `too_many`, `failed`; other text is refused, so nothing private can be in it. `unreachable`: a part the source does not return for those days (for example a channel that gives only its latest posts). It stays a named gap and is not asked for again.
   - A day that stays partial twice is not asked for again either; the page names it.

**Privacy.** What counts as private depends on where it happened:

- **A channel or shared room** listed in `spaces`: give its name in `space`, exactly as listed. It counts however few people are in it.
- **Any other chat**: give `members`, the number of people in it, looked up after the search has returned it, and leave `space` NULL. Leave out one-to-one chats and chats of two or fewer or an unknown number of people. A row whose `space` the setup does not list, or whose object is an item of another source's chats, is judged as a chat, in any source.
- **Mail** counts, also when it goes to one person. Leave out mail marked private and mail that is plainly personal; the board cannot tell those apart. `members` stays NULL.
- **Meetings** count, also small ones, unless they are marked private. `members` and `space` stay NULL.

Write no row, not even a staged one, for what is left out; still count it in `rows_read`. The board refuses the whole commit when one is in it, or when `source` is not one that reports activity (`act_private`), so nothing private reaches the ledger or its history; the collector removes the rows and commits again. Agents leave them out of `agent_acts` as well.

**Meetings.** `response` is `accepted` or `organized`; leave out events that were declined, tentative, unanswered or cancelled. They are listed as on the person's calendar and never support a sentence: a response does not show that somebody came. An outcome of a meeting needs its own act (a decision, a message, a note).

**Agents that work for the person** record what they did here, in the board's own data, so it is not taken for the person's work. Nothing changes in the change, message or document other people see. List them in `recap.agents` (they get write access to the ledger; the board's agent and target agents already have it) and give each this rule: after finishing something for the person, run one `data_sql` with `commit` and `rebase: true`:

```sql
INSERT INTO w.agent_acts ("at", agent, source, members, space, verb, object, url, title, line)
VALUES (now(), current_actor(), 'code', NULL, NULL, 'finished', NULL, 'https://example.org/changes/7', 'Export fix', 'Merged after two approvals');
```

`source` is the board's source ID, always required; `members` the number of people, required for a chat; `space` the channel, as listed in the source's `spaces`, instead of `members`. An act in a chat of two or fewer people is refused, and one from it must not be recorded under another verb or as a space. `url` or `object` must be the one the source reports; that is how the same work found under the person's account becomes the agent's. A finished board run that links to it, or the person's own Done, does the same. Agent work that is neither on the board nor recorded this way stays unknown or missing.

**Asking.** "What did I do on X in November?" is answered from `w.acts` (facts), `w.recap_text` (what was written) and `w.activity_days` (what was read completely); any agent with read access to the ledger can query them.

## Calendar, quick input and My Day

- **Calendar.** A source with `kinds: ["calendar"]` stages events, no items, into `w.stage_calendar (sweep_id, source, id, starts_at, ends_at, title, attendees, url)`. Use a skill collector. The board keeps those of the next 7 days; an `id` must be unique across all calendars. A meeting within `calendar.prep_hours` (default 12) is marked for preparation; one that ended within two days is marked to process.
- **Quick input** takes plain text and https links. The interpret schedule turns it into a proposal. Actions that may run without asking run; the rest wait for the person on the board.
- **`my_day_feed`** is stored for My Day.

## Something else

**Something else…** stands last in the start menu and in the menu of every item. The person writes in their own words what to do, for example "reply that I will look at it next week, and remind me then". The agent they start it with gets the words unchanged with the item and does all of it: the words are the person's permission for those steps and for nothing else. That agent needs the tools for what people will ask, such as sending in the board's chat source; the board's own changes it makes with the board's actions (`deliverable_action_run`). A reminder is `snooze` with `until` and `remind`: at that time the item is back under Next up with the reminder, also when its source has closed it. Private notes stay the person's: no agent writes them.

## The board's chat

The **Chat** button on the board opens a chat with the board agent about this board. It reads what the person sees and runs the board's own actions as that person, with the same checks and the same Undo. It has no other tools, no memory and no web. It leaves out applying a proposal and acting in a source: the person presses those.

The owner can also have it start and steer agents on items, for example "have the three oldest review requests reviewed and tell me the result". It uses the same verbs as the row's buttons, tells each result once when the work it started ends, and cannot give an approval.

Whoever may press the board's buttons can chat, and every chat runs on the owner's agent. In a shared project that is every member, so say so before you share a board. Everyone else sees no chat.

## Quick filters

Each page shows its kinds with the most items as one-tap chips. The person's own quick filters stand before them; they save one with **Save as quick filter** in the Filter panel. When they ask you for one, run one `data_sql` with `commit` and `rebase: true`:

```sql
INSERT INTO w.filters (id, page, name, filter, created_at, updated_at)
VALUES (CAST(uuid() AS VARCHAR), 'board', $name, CAST($filter AS JSON), now(), now())
```

- `page` is `overview` (Today), `board`, `areas`, `agents` or `sources`. At most 12 a page, each name once.
- `filter` holds only what narrows, for example `{"facets": {"f_kind": ["Request"], "f_owner": ["me"]}, "search": "", "params": {"board_view": "all"}}`. Values of one facet are alternatives; facets and search all apply.
- Facets hold what the board shows: `f_area`, `f_source`, `f_kind`, `waiting_label` and `f_labels` take the label in the board's language. Others take a fixed value: `f_owner` (`me`, `agent`, `others`, `none`), `priority_level` (`urgent`, `high`, `normal`, `low`), `f_fresh` (`fresh`, `stale`, `gap`, `missing`, `unread`), `f_state` (a lane; not on `board`), `col` (a column; only on `board`).
- On `agents` the facets are `verb` (a core verb such as `investigate`), `agent` (the name shown), `state` (`done`, `failed`, `cancelled`), `f_source` and `f_area`.
- `board_view` (only on `board`) is `mine`, `moved`, `unowned` or `all`.

Rename with `UPDATE w.filters SET name = $name, updated_at = now() WHERE id = $id`; remove with `DELETE FROM w.filters WHERE id = $id`.

## The stage

A sweep gives a skill collector the statements to write; this is what they mean. Every collector writes rows into `w.stage_items` and one row per source into `w.stage_status (sweep_id, source, ok, error)`. `w.staged` shows the stage as the merge reads it, with the lane of each row and, in `problem`, why a row would be refused.

| Column | Value |
|---|---|
| `sweep_id`, `source` | the sweep's and the source's ID |
| `key` | the item's stable ID, starting with the source's `key_prefix` |
| `kind`, `status` | a pair of `w.lane_map` |
| `title` | 1 to 300 characters |
| `summary_md` | at most 500 characters, in the collector's own words |
| `url` | https or NULL |
| `owner` | the source's ID of who owns the item; for something the person authored, the author |
| `waiting_on` | who must act next; for a request of the person, the person; for the person's own item, the person only when the source shows the next move is theirs (an answer or a change was asked of them), not merely because they own it or it is assigned to them; NULL when nobody is named |
| `updated_at` | when the object last changed in the source |
| `last_activity_at`, `last_actor` | when someone last acted on it, and who |
| `last_comment`, `asks_me` | one line on the last comment or message (at most 300 characters), and whether it asks something of the person; both NULL without comments |
| `due_at`, `priority` | as the source states them |
| `thread` | the source's ID of the conversation it belongs to |
| `closes` | the key of another item this one resolves |
| `labels` | a JSON list |
| `attrs` | a JSON object of facts, such as `board_status` (the source's own column), a scope or a severity; `names` maps IDs to display names |
| `system`, `last_verified_at`, `evidence_line` | optional: the source's system, when it was checked, where it was seen |

Someone else's work is a request to the person (a kind of the `request` family) only when they were asked to check it, by name or through a team, or have already checked it. With no request open any more: when the person checked it, the status says so, also while the changes they asked for are open; when the request was withdrawn before they did, or they were never asked, it is no item. It never gets the kind of the person's own work. The kind's own line in the vocabulary names the statuses. A question to the person in its discussion is an `ask`.

When the evidence a status needs cannot be read, the status is the kind's `unknown`, never the likeliest one. A change under review whose required checks cannot be read is `unknown` even when its review state can; merged and closed come from the change's own state.

Give every row at least one of `updated_at` and `last_activity_at`: they drive ranking, chasing and cleanup. A source whose rows lack both gets a `gap` log entry naming how many. `last_activity_missing` in `w.source_health.checks` only says that a source gives no activity times; it is not a failed read. Write plain text, not JSON strings.

## Merging and closing

**Links.** A staged row that belongs to work already on the board becomes a link of that item instead of a new item: the same `url`, the same `thread`, or a `closes` naming the other row's key. `w.staged_links` shows where each row goes (`attach_to`). An item's lane is the most urgent lane of its links.

**What counts as a change.** The merge compares items by a fingerprint of kind, status, owner, waiting on, url, `attrs.board_status` and the kind's `fingerprint_attrs` (`w.kind_defs`). Another title, summary, due date, priority or attribute updates the item without counting as a change. Never compute or write a fingerprint yourself. A sweep's `checks` name rows whose `attrs` were not stored because they are not a JSON object (`attrs_dropped`).

**Closing.** When a sweep reads a source completely (a full read, status ok and no page left), the merge closes every open item of that source the read did not see, with the status `gone` ("No longer in source"). A paged read counts what all its pages saw. An item that shows up again gets its status back.

- A hand-entered item (a `manual:` key, or work the person added with a link, whatever its key) and one the person reopened stay open instead and show "Not found in its source". A hand-entered item closes only when a staged row reports a finished status; a reopened one follows the normal rule again once its source has it.
- **When a full read misses many at once**, it closes none of them yet. "Many" is more than two and more than a tenth of the source's open items (updates aside). Those the read before still found stay open and show "Not found in its source", the source's health says that the read looks incomplete, and the next complete full read closes those it does not find either. The rule is this careful because a read can call itself complete and still have skipped a page or added a date limit: holding a real change back costs one more full read, closing open work by mistake loses it. A normal day, when an item or two disappear, and the first full read after you changed what the source reads (`kinds`, `scope`, `collect`, keys) close at once.
- Updates (family `update`) close as `expired` after `curation.update_expire_days`.
- Collectors never stage `gone` or `expired`. A kind that maps either one itself keeps its own meaning, and the merge then closes nothing of that kind that way.

**A source you remove.** Taking a source out of `sources` stops its reading and closes nothing. Its open items stay on the board, where the person or you finish them, and show **No longer read** in their note and in the Freshness filter, since no sweep can tell when they change. Before you remove a source, ask whether its open items should stay. The recap goes on naming them with the day they were last read, when the source said `conversations: false`; items of a source with chats stay out of it. The board remembers that setting in `w.known_sources`. A source removed before 0.2.35 is unknown there and stays out until you add it, once the person confirms that nobody writes to each other in chats there:

```sql
INSERT INTO w.known_sources (source, label, conversations) VALUES ($source, $label, false)
```

Adding the source again under the same `id` and `key_prefix` takes its items up again.

**What the person adds.** Work from Add work or the quick input belongs to the person (the first of `owners`), so it shows under My items. Once a source reads its link, an owner the source gives wins. The recap names it only when every link of it and of the input that made it was read by the board from a source with `conversations: false`.

**A source that is not read.** When a sweep stops or cannot read a source, that is no read: the source is due again at the next quick sweep, then after growing pauses of at most 30 minutes. A sweep waits at most 5 minutes for an unavailable model (a usage limit, an outage), then goes on without that agent step; program and feed sources are read as usual. When other saves get in first, a sweep saves its reads, judgements and recaps again for a minute or more; only when the ledger stays busy that long does it fail or show the source as not read. The check of the quick sweep does not wait like that for its merge: it stops and runs again a minute later. Its items stay as they were; nothing closes because of it. When it was not read for clearly longer than its interval (three times the interval at which it is really read, at least 30 minutes; a skill source counts at least 30 minutes as its interval and only working hours; `SELECT * FROM w.source_cadence`), its items are dimmed, the Overview and Sources say "Not read since …" (`SELECT * FROM w.source_health`), and the app's health shows a warning (`data_stale`). All of it clears with the next read. Each row shows when it was last checked (`last_verified_at`).

## Seeding the board

To fill the board once, for example from an export:

1. The board agent stages rows with one `data_sql` commit: `INSERT INTO w.stage_items (...)` with `sweep_id` = a new seed ID of its choice (for example `seed_<date>`), `source` = a configured source and keys with that source's prefix.
2. Check that `SELECT * FROM w.staged WHERE sweep_id = '<seed>' AND (problem IS NOT NULL OR lane IS NULL)` is empty. The ledger also refuses a commit with a missing title or a link that is not https.
3. Run the board's `sweep_now` action with `inputs` `{"seed": "<seed ID>"}`. The next quick sweep merges the rows, also outside working hours.

A seed does not count as a read of its sources, so the next live sweep still reads everything since the last live read. To discard a seed, delete its rows before it is merged. Without `seed`, `sweep_now` asks for a full sweep.

## Notes

- The `note` action with a `key` adds a private note to that item. Without a `key` it records a line in the activity log, for example about something the board is missing.
- An update of the package waits up to two minutes for a running sweep or other board task and holds new ones meanwhile. It reports `tasks_running` only when they still run then.
