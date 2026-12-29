# Setting up Work board

Work board is a project app. Set it up in the project whose work it tracks. Any data, ticketing or communication system can be a source; the board knows nothing about a system beyond what its setup says.

- `agent`: the board agent. It is the only agent that reads sources and the only agent with write access to the ledger. It cannot be changed later.
- `sources`: one entry per source. Every source's `agent` must be the board agent; the plan refuses any other agent.
  - `key_prefix` (default `<system>:`): every key of the source starts with it. The merge and the ledger guard refuse a staged row whose key does not, so a seed and a sweep cannot write the same item under two keys. `key_rule` is a short description of how a key is built (for example `<prefix><project>#<number>`); the sweep gives it to the agent collecting a skill source. No source's prefix may start another's (two sources of one system each need their own `key_prefix`); the setup is refused otherwise.
  - `collect.kind = "program"`: `ref` is the canonical ID (`builtin:…` or `mcp:…`) of a read-only tool. A skill's own program tool (`skill:…`) cannot run inside the sweep program and is refused at setup; use `collect.kind = "skill"` for it. Each call passes only those of `mode` (`full`, `delta` or `item`), `since` (the last complete read) and `key` (for a one-item refresh) that the tool's input schema declares, read from the tool's schema when the sweep runs; a null value is left out, so a tool without these parameters is called without them. `collect.args` is an object of fixed arguments merged into every call, for example a server-side filter `{"active": true}`; on a name clash `args` wins. Without a transform it returns `{"rows": [...]}` with the stage fields below. With `collect.transform`, it may return anything: the transform is one SQL `SELECT` (or `WITH … SELECT`, no `;`) over `result.data`, the tool's whole result as JSON, that yields stage columns by name; `source`, `sweep_id` and a missing `system` are filled in. It runs deterministically inside the sweep, without a model, and sees only `result`, not the ledger. Example for a tool that returns `{"alerts": [{"id": …, "name": …, "severity": …}]}`:
    `SELECT 'alerts:' || (a->>'id') AS key, 'alert' AS kind, a->>'name' AS title, CASE a->>'severity' WHEN 'critical' THEN 'firing_critical' ELSE 'firing_warning' END AS status FROM (SELECT unnest(from_json(data->'alerts', '["json"]')) AS a FROM result)`
    A transform that fails makes the source a gap of that sweep; the others still merge.
  - `collect.kind = "skill"`: `ref` is a skill the board agent loads to read the source. Skill sources are read at most every 30 minutes in quick sweeps, and only when `delta_minutes` is 30 or less; full sweeps read them every weekday morning.
  - `collect.kind = "feed"`: `ref` is a data artifact of the same project with an `items` table in the stage shape; a feed from another project is a gap of every sweep.
  - Keep `cleanup` false for a mail source while another workflow still archives that mailbox.
- `lanes`: the vocabulary. The ledger's `status_lanes` table holds defaults; each `lanes` entry `{kind, status, lane, definition?}` adds a pair or overrides a default one (lane `needs_you`, `waiting`, `watch` or `done`; `done` closes the item). `definition` is one line on what the status means and what evidence it needs (an override without one keeps the default's); give every added status one. Every kind also has the status `unknown` in lane `watch`, for an item whose status the collector cannot read; a setup may move it to another lane but not to `done`. Read the effective vocabulary with `SELECT kind, status, lane, definition FROM w.lane_map`. The sweep puts the vocabulary of a skill source's kinds, with the definitions, into the collecting agent's instructions and tells it to use `unknown` when evidence is missing; a program source's transform should do the same. Kinds and statuses are lowercase identifiers. Changing `lanes` moves existing items at the next sweep.
- `owners`: the person's IDs in the sources (user names, emails). An item whose pair maps to `waiting`, whose `owner` is one of them and whose move it is goes to `needs_you`. It is the person's move when `waiting_on` is empty or one of `owners`, or when its `kind/status` is in `owner_statuses`. An own item waiting on someone else (`waiting_on` names another person, for example the reviewer of the person's pull request) stays in `waiting`.
- `owner_statuses`: `kind/status` pairs mapped to `waiting` (for example `issue/in_progress`) in which an own item is the person's move even though it names someone in `waiting_on`. Default none.
- `working_hours` and `timezone` decide when quick sweeps run. The full sweep runs weekdays at 08:30 in the setup time zone.
- `workers` (up to 4, default the board agent) and `workflows` (`review`, `reply`, `implement`) are stored for starting work from the board.
- `targets`, `authorize`, `pipelines`, `calendar` and `my_day_feed`: see below.

Ask the person before setting it up; it creates the sweep schedules under the board agent, the interpret and apply schedules under it, and one act schedule per target under that target's agent.

## Targets

A proposal acts on the board itself (target `board`) or in a target the setup lists. Each target is `{id, type, label, agent, skill?, tool?, system?}`: `type` is `tickets`, `notes`, `chat` or `mail`; `agent` is the board agent or one of `workers` and is the agent that acts there; `skill` or `tool` (`builtin:…`/`mcp:…`) is how it acts; `system` names the source system its results link back to. The setup grants each target agent other than the board agent write access to the ledger, so it can record its results. A `journal` target (§3) needs a check that its agent may write the person's Journal, which a setup cannot make yet, so this version refuses it; `journal.capture` stays `never`. The action kinds and the target types each runs in are the board's registry (`SELECT kind, target, type, mode, reason FROM w.action_policy`).

## Authorization

`authorize` is a list of rules `{kind, target?, mode}` with mode `auto` (runs without asking), `ask` (the person approves it in the proposal) or `never`. A rule for a kind and a target wins over a rule for the kind alone; of two equal rules the later wins; without a rule the board asks. Ask the person which kinds may run without asking. Give `auto` only for actions that are routine for that person, and never for `message.send` to a target unless the person said messages there may go out in their name: a `message.send` that is not `auto` always waits for the person in a draft gate, where they can edit the text. `pipeline.start` is `never` until the board runs pipelines.

Modes are not the agent's choice. The interpret agent writes each action with the mode of `w.action_policy`, the ledger guard refuses any other mode, an agent can mark only an `auto` action to run, only a person approves, and every apply step checks the policy again and stops when the ledger's `targets` or `authorize` differ from the setup's.

## Pipelines

`pipelines` (`{id, label, stages: [{id, kind, …}]}`, kinds `agent`, `gate`, `wait`, `action`) are stored for the next board update, which runs them. Nothing starts a pipeline yet.

## Calendar, quick input and My Day

- `calendar.prep_hours` (default 12): a meeting within that many hours is marked for preparation; a meeting that ended within two days is marked to process. A source stages events into `w.stage_calendar (sweep_id, source, id, starts_at, ends_at, title, attendees, url)`.
- The board's quick input takes plain text and https links. The interpret schedule turns it into a proposal; actions that may run without asking run, the rest wait for the person on the board.
- `my_day_feed` is stored for My Day.

## Updating from 0.1

The update converts the ledger to version 3 in place: every item keeps its key (now its `id`), lane, person state, snooze, journal link and log, and gets one `origin` link with its source facts. Fingerprints of a ledger that never ran formula version 2 are recomputed in the same step. Nothing else needs doing; add `targets` and `authorize` when the person wants proposals to act outside the board.

## The stage

Every collector writes rows into `w.stage_items` (columns `sweep_id, source, key, system, kind, url, title, summary_md, status, owner, waiting_on, due_at, priority, last_verified_at, evidence_line, thread, closes`) and one row per source into `w.stage_status (sweep_id, source, ok, error)`. Text values are plain text; a JSON string (`'"abc"'`) is read as its text and a JSON null as NULL, so values copied from a JSON source match. `url` is https or NULL, `title` 1 to 300 characters, `summary_md` at most 500, `kind`/`status` a pair of `w.lane_map`. `w.staged` shows the stage as the merge reads it, with the lane each row gets and, in `problem`, why a row would be refused.

A staged row that belongs to work already on the board becomes a link of that item instead of a new item: the same `url`, the same `thread` (a conversation or thread ID of the source), or a `closes` naming the other row's key (a change that closes an issue). `w.staged_links` shows where each row goes (`attach_to`). An item's lane is the most urgent lane of its links.

The merge compares items by a fingerprint it computes itself (formula version 2): `md5(concat_ws('|', kind, status, title, coalesce(url, ''), coalesce(summary_md, ''), coalesce(owner, ''), coalesce(waiting_on, ''), coalesce(CAST(due_at AS VARCHAR), ''), coalesce(CAST(priority AS VARCHAR), '')))`. Never compute or write fingerprints yourself. An item with one link has that link's fingerprint; an item with more has the md5 of its links' fingerprints.

## Seeding the board

To fill the board once, for example from an export, the board agent stages rows under one seed ID of its choice (for example `seed_<date>`) with one `data_sql` commit: `INSERT INTO w.stage_items (...)` rows with `sweep_id` = the seed ID and `source` = a configured source ID, keys with that source's prefix. Check `SELECT * FROM w.staged WHERE sweep_id = '<seed>' AND (problem IS NOT NULL OR lane IS NULL)` is empty, then run the board's `sweep_now` action with input `seed` = the seed ID. The next quick sweep merges the staged rows as a sweep of the sources they name, whether or not it is working time; it does not count as a read of those sources, so the next live sweep still reads everything since the last live read. Until it is merged a seed stays staged; to discard it, delete its rows. Use a new seed ID each time. Without `seed`, `sweep_now` asks for a full sweep.

## Notes

The `note` action records a note in the activity log; its `key` is optional, so a note about something the board is missing needs none.

Each row shows when its item was last checked (`last_verified_at`). While a source's latest sweep read failed, its rows are dimmed and say since when the source is unavailable (`SELECT * FROM w.source_health`).
