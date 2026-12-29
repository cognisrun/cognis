# Setting up Work board

Work board is a project app. Set it up in the project whose work it tracks.

- `agent`: the board agent. It is the only agent that reads sources and the only agent with write access to the ledger. It cannot be changed later.
- `sources`: one entry per source. Every source's `agent` must be the board agent; the plan refuses any other agent.
  - `collect.kind = "program"`: `ref` is the canonical ID (`builtin:…` or `mcp:…`) of a read-only tool. A skill's own program tool (`skill:…`) cannot run inside the sweep program and is refused at setup; use `collect.kind = "skill"` for it. It is called with `mode` (`full`, `delta` or `item`), `since` (the last complete read, or null) and `key` (for a one-item refresh) and returns `{"rows": [...]}` with the fields `key, system, kind, url, title, summary_md, status, owner, waiting_on, due_at, priority, last_verified_at, evidence_line`.
  - `collect.kind = "skill"`: `ref` is a skill the board agent loads to read the source. Skill sources are read at most every 30 minutes in quick sweeps, and only when `delta_minutes` is 30 or less; full sweeps read them every weekday morning.
  - `collect.kind = "feed"`: `ref` is a data artifact of the same project with an `items` table in the stage shape; a feed from another project is a gap of every sweep.
  - `kind`/`status` pairs come from the ledger's `status_lanes` table.
  - Keep `cleanup` false for a mail source while another workflow still archives that mailbox.
- `working_hours` and `timezone` decide when quick sweeps run. The full sweep runs weekdays at 08:30 in the setup time zone.
- `workers` (up to 4, default the board agent) and `workflows` (`review`, `reply`, `implement`) are stored for starting work from the board in a later version.

Ask the person before setting it up; it creates two schedules that run under the board agent.
