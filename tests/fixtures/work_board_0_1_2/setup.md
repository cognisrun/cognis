# Setting up Work board

Work board is a project app. Set it up in the project whose work it tracks. Any data, ticketing or communication system can be a source; the board knows nothing about a system beyond what its setup says.

- `agent`: the board agent. It is the only agent that reads sources and the only agent with write access to the ledger. It cannot be changed later.
- `sources`: one entry per source. Every source's `agent` must be the board agent; the plan refuses any other agent.
  - `key_prefix` (default `<system>:`): every key of the source starts with it. The merge and the ledger guard refuse a staged row whose key does not, so a seed and a sweep cannot write the same item under two keys. `key_rule` is a short description of how a key is built (for example `<prefix><project>#<number>`); the sweep gives it to the agent collecting a skill source. No source's prefix may start another's (two sources of one system each need their own `key_prefix`); the setup is refused otherwise.
  - `collect.kind = "program"`: `ref` is the canonical ID (`builtin:…` or `mcp:…`) of a read-only tool. A skill's own program tool (`skill:…`) cannot run inside the sweep program and is refused at setup; use `collect.kind = "skill"` for it. It is called with `mode` (`full`, `delta` or `item`), `since` (the last complete read, or null) and `key` (for a one-item refresh). Without a transform it returns `{"rows": [...]}` with the stage fields below. With `collect.transform`, it may return anything: the transform is one SQL `SELECT` (or `WITH … SELECT`, no `;`) over `result.data`, the tool's whole result as JSON, that yields stage columns by name; `source`, `sweep_id` and a missing `system` are filled in. It runs deterministically inside the sweep, without a model, and sees only `result`, not the ledger. Example for a tool that returns `{"alerts": [{"id": …, "name": …, "severity": …}]}`:
    `SELECT 'alerts:' || (a->>'id') AS key, 'alert' AS kind, a->>'name' AS title, CASE a->>'severity' WHEN 'critical' THEN 'firing_critical' ELSE 'firing_warning' END AS status FROM (SELECT unnest(from_json(data->'alerts', '["json"]')) AS a FROM result)`
    A transform that fails makes the source a gap of that sweep; the others still merge.
  - `collect.kind = "skill"`: `ref` is a skill the board agent loads to read the source. Skill sources are read at most every 30 minutes in quick sweeps, and only when `delta_minutes` is 30 or less; full sweeps read them every weekday morning.
  - `collect.kind = "feed"`: `ref` is a data artifact of the same project with an `items` table in the stage shape; a feed from another project is a gap of every sweep.
  - Keep `cleanup` false for a mail source while another workflow still archives that mailbox.
- `lanes`: the vocabulary. The ledger's `status_lanes` table holds defaults; each `lanes` entry `{kind, status, lane}` adds a pair or overrides a default one (lane `needs_you`, `waiting`, `watch` or `done`; `done` closes the item). Read the effective vocabulary with `SELECT kind, status, lane FROM w.lane_map`. Kinds and statuses are lowercase identifiers. Changing `lanes` moves existing items at the next sweep.
- `owners`: the person's IDs in the sources (user names, emails). An item whose pair maps to `waiting` but whose `owner` is one of them goes to `needs_you`: the person owns it, so nobody else will move it.
- `working_hours` and `timezone` decide when quick sweeps run. The full sweep runs weekdays at 08:30 in the setup time zone.
- `workers` (up to 4, default the board agent) and `workflows` (`review`, `reply`, `implement`) are stored for starting work from the board.

Ask the person before setting it up; it creates two schedules that run under the board agent.

## The stage

Every collector writes rows into `w.stage_items` (columns `sweep_id, source, key, system, kind, url, title, summary_md, status, owner, waiting_on, due_at, priority, last_verified_at, evidence_line`) and one row per source into `w.stage_status (sweep_id, source, ok, error)`. Text values are plain text; a JSON string (`'"abc"'`) is read as its text and a JSON null as NULL, so values copied from a JSON source match. `url` is https or NULL, `title` 1 to 300 characters, `summary_md` at most 500, `kind`/`status` a pair of `w.lane_map`. `w.staged` shows the stage as the merge reads it, with the lane each row gets and, in `problem`, why a row would be refused.

The merge compares items by a fingerprint it computes itself (formula version 2): `md5(concat_ws('|', kind, status, title, coalesce(url, ''), coalesce(summary_md, ''), coalesce(owner, ''), coalesce(waiting_on, ''), coalesce(CAST(due_at AS VARCHAR), ''), coalesce(CAST(priority AS VARCHAR), '')))`. Never compute or write fingerprints yourself. Items written under another formula are recomputed once at the next merge, so an item that did not change is not reported as changed.

## Seeding the board

To fill the board once, for example from an export, the board agent stages rows under one seed ID of its choice (for example `seed_<date>`) with one `data_sql` commit: `INSERT INTO w.stage_items (...)` rows with `sweep_id` = the seed ID and `source` = a configured source ID, keys with that source's prefix. Check `SELECT * FROM w.staged WHERE sweep_id = '<seed>' AND (problem IS NOT NULL OR lane IS NULL)` is empty, then run the board's `sweep_now` action with input `seed` = the seed ID. The next quick sweep merges the staged rows as a sweep of the sources they name, whether or not it is working time; it does not count as a read of those sources, so the next live sweep still reads everything since the last live read. Until it is merged a seed stays staged; to discard it, delete its rows. Use a new seed ID each time. Without `seed`, `sweep_now` asks for a full sweep.

## Notes

The `note` action records a note in the activity log; its `key` is optional, so a note about something the board is missing needs none.
