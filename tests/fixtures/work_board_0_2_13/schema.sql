-- Ledger v4 (docs/specs/work-board-v2.md §1, §14.2). A new board starts in this
-- shape; a 0.1 or 0.2.0 ledger reaches it through the `migrate` maintain step
-- (migrate.json). The vocabulary is not stored here: it comes from the presets and
-- the setup (lanes.sql).
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
-- One unit of work. The sweep owns the collected columns (refreshed from the item's
-- links), a person owns the person columns; guard.sql checks that neither writer
-- changed the other's. `id` is the origin link's key for collected items.
CREATE TABLE items (
  id TEXT PRIMARY KEY,
  title TEXT NOT NULL,
  kind TEXT NOT NULL,
  owner TEXT,
  holder TEXT,
  holder_kind TEXT,
  waiting_on TEXT,
  lane TEXT NOT NULL,
  priority INTEGER,
  due_at TIMESTAMPTZ,
  plan_day DATE,
  plan_rank INTEGER,
  estimate_min INTEGER,
  next_action TEXT,
  last_said TEXT,
  last_said_by TEXT,
  last_said_at TIMESTAMPTZ,
  owner_seen_at TIMESTAMPTZ,
  person_state TEXT,
  person_fingerprint TEXT,
  snoozed_until TIMESTAMPTZ,
  journal_item_id TEXT,
  first_seen_at TIMESTAMPTZ NOT NULL,
  updated_at TIMESTAMPTZ,
  fingerprint TEXT NOT NULL,
  summary_md TEXT,
  last_seen_at TIMESTAMPTZ NOT NULL,
  last_verified_at TIMESTAMPTZ,
  sweep_id TEXT NOT NULL,
  swept_at TIMESTAMPTZ NOT NULL,
  sweep_check TEXT NOT NULL,
  person_at TIMESTAMPTZ,
  person_check TEXT,
  family TEXT,
  area TEXT,
  labels JSON,
  attrs JSON,
  severity TEXT,
  group_key TEXT
);
-- The objects in the sources an item consists of. `state` is the source's status
-- in the kind's vocabulary (lane_map); the other fact columns are the link's own.
CREATE TABLE links (
  item_id TEXT NOT NULL,
  system TEXT NOT NULL,
  kind TEXT NOT NULL,
  key TEXT NOT NULL UNIQUE,
  url TEXT,
  title TEXT NOT NULL,
  state TEXT NOT NULL,
  role TEXT NOT NULL,
  first_seen_at TIMESTAMPTZ NOT NULL,
  last_seen_at TIMESTAMPTZ NOT NULL,
  source TEXT NOT NULL,
  summary_md TEXT,
  owner TEXT,
  waiting_on TEXT,
  due_at TIMESTAMPTZ,
  priority INTEGER,
  thread TEXT,
  closes TEXT,
  last_verified_at TIMESTAMPTZ,
  fingerprint TEXT NOT NULL,
  labels JSON,
  attrs JSON,
  updated_at TIMESTAMPTZ,
  last_activity_at TIMESTAMPTZ,
  last_actor TEXT,
  last_comment TEXT,
  asks_me BOOLEAN
);
CREATE TABLE promises (
  id TEXT PRIMARY KEY, item_id TEXT, direction TEXT NOT NULL, who TEXT NOT NULL, text TEXT NOT NULL,
  due_at TIMESTAMPTZ, link_key TEXT, state TEXT NOT NULL, created_at TIMESTAMPTZ NOT NULL
);
CREATE TABLE events (
  id TEXT PRIMARY KEY, calendar TEXT NOT NULL, starts_at TIMESTAMPTZ NOT NULL, ends_at TIMESTAMPTZ,
  title TEXT NOT NULL, attendees JSON, item_ids JSON NOT NULL, prep_state TEXT, processed_state TEXT,
  url TEXT, last_seen_at TIMESTAMPTZ NOT NULL
);
CREATE TABLE proposals (
  id TEXT PRIMARY KEY, origin TEXT NOT NULL, input_ref TEXT, created_at TIMESTAMPTZ NOT NULL,
  state TEXT NOT NULL, summary TEXT, decided_at TIMESTAMPTZ, input_text TEXT, input_links JSON, interpreted_at TIMESTAMPTZ
);
-- "group" is a keyword: quote it. `mode` is computed from the setup's authorize
-- rules when the agent writes the action (guard.sql), never chosen by the agent.
CREATE TABLE proposal_actions (
  proposal_id TEXT NOT NULL, n INTEGER NOT NULL, "group" TEXT NOT NULL, kind TEXT NOT NULL,
  target TEXT NOT NULL, title TEXT NOT NULL, params JSON NOT NULL, item_id TEXT, mode TEXT NOT NULL,
  selected BOOLEAN NOT NULL, result TEXT, result_ref TEXT, reason TEXT, authorized TEXT,
  authorized_at TIMESTAMPTZ, claimed_at TIMESTAMPTZ, done_at TIMESTAMPTZ,
  PRIMARY KEY (proposal_id, n)
);
CREATE TABLE waits (
  work_id TEXT NOT NULL, stage TEXT NOT NULL, key TEXT NOT NULL, generation INTEGER NOT NULL,
  link_key TEXT NOT NULL, until JSON NOT NULL, fail_on JSON, opened_at TIMESTAMPTZ NOT NULL,
  closed_at TIMESTAMPTZ
);
-- "at" is a DuckDB keyword: quote it in DDL and unqualified references, or qualify it (l.at).
CREATE TABLE evidence (key TEXT NOT NULL, source TEXT NOT NULL, url TEXT, "at" TIMESTAMPTZ NOT NULL, line TEXT);
CREATE TABLE runs (
  work_id TEXT PRIMARY KEY, key TEXT NOT NULL, verb TEXT NOT NULL, agent TEXT,
  started_at TIMESTAMPTZ, final_state TEXT, result_md TEXT, result_ref TEXT, finished_at TIMESTAMPTZ,
  cost_usd DOUBLE, authorized JSON
);
CREATE TABLE stage_events (
  work_id TEXT NOT NULL, stage TEXT NOT NULL, kind TEXT NOT NULL, owner TEXT, state TEXT NOT NULL,
  "at" TIMESTAMPTZ NOT NULL, evidence JSON, authorized TEXT
);
-- run: the schedule's mode (full or delta) that opened the sweep. Each schedule runs
-- one task at a time, so a run finds an unfinished sweep of its own run abandoned.
-- partial: the sources it read incompletely (not ok, but rows staged); gaps holds them too.
-- abandoned: closed by a later sweep without a merge; it read nothing, so source health
-- does not count it as a read.
CREATE TABLE sweeps (
  sweep_id TEXT PRIMARY KEY, mode TEXT NOT NULL, sources JSON NOT NULL, item_key TEXT,
  started_at TIMESTAMPTZ NOT NULL, finished_at TIMESTAMPTZ,
  coverage JSON, gaps JSON, new INTEGER, changed INTEGER, retired INTEGER, run TEXT, partial JSON,
  abandoned BOOLEAN
);
CREATE TABLE log ("at" TIMESTAMPTZ NOT NULL, key TEXT, actor TEXT NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL);
CREATE TABLE stage_items (
  sweep_id TEXT NOT NULL, source TEXT NOT NULL, key TEXT NOT NULL, system TEXT, kind TEXT, url TEXT,
  title TEXT, summary_md TEXT, status TEXT, owner TEXT, waiting_on TEXT, due_at TIMESTAMPTZ,
  priority INTEGER, last_verified_at TIMESTAMPTZ, evidence_line TEXT, thread TEXT, closes TEXT,
  labels JSON, attrs JSON, updated_at TIMESTAMPTZ, last_activity_at TIMESTAMPTZ, last_actor TEXT,
  last_comment TEXT, asks_me BOOLEAN
);
CREATE TABLE stage_calendar (
  sweep_id TEXT NOT NULL, source TEXT NOT NULL, id TEXT NOT NULL, starts_at TIMESTAMPTZ,
  ends_at TIMESTAMPTZ, title TEXT, attendees JSON, url TEXT
);
CREATE TABLE stage_status (sweep_id TEXT NOT NULL, source TEXT NOT NULL, ok BOOLEAN NOT NULL, error TEXT);
-- The board agent's judgement of the open items (the curate step of a full sweep,
-- curate.md): it writes curation_stage, the curated step publishes the valid rows
-- into curation, counts them in curations and empties the stage. A curation holds
-- while its item's fingerprint is the one it judged (w.board_items).
CREATE TABLE curation (
  item_id TEXT PRIMARY KEY, verdict TEXT NOT NULL, reason TEXT, why TEXT, next_step TEXT,
  rank INTEGER, top INTEGER, priority TEXT, merge_into TEXT, fingerprint TEXT NOT NULL,
  sweep_id TEXT NOT NULL, curated_at TIMESTAMPTZ NOT NULL, defer_until TIMESTAMPTZ,
  -- Where the item is already tracked (a journal entry, a todo), as the curation saw it.
  tracked_in TEXT
);
CREATE TABLE curation_stage (
  sweep_id TEXT, item_id TEXT, verdict TEXT, reason TEXT, why TEXT, next_step TEXT,
  rank INTEGER, top INTEGER, priority TEXT, merge_into TEXT, defer_until TEXT, tracked_in TEXT
);
CREATE TABLE curations (sweep_id TEXT PRIMARY KEY, items INTEGER, rejected INTEGER, curated_at TIMESTAMPTZ);
-- The fingerprint of each item the curation was given: a judgement of an item that
-- changed before the curation committed is not applied (the next full sweep judges it).
CREATE TABLE curation_seen (sweep_id TEXT NOT NULL, item_id TEXT NOT NULL, fingerprint TEXT NOT NULL);
-- What the person set on an item that no sweep or curation changes: its priority
-- (urgent, high, normal, low). Clearing it deletes the row.
CREATE TABLE prefs (item_id TEXT PRIMARY KEY, priority TEXT, set_at TIMESTAMPTZ NOT NULL);
-- The person marked the item as tracked elsewhere (`tracked_in` names where, or is
-- empty); it holds while the item's fingerprint is the one they marked.
CREATE TABLE tracked (item_id TEXT PRIMARY KEY, tracked_in TEXT NOT NULL, fingerprint TEXT NOT NULL, set_at TIMESTAMPTZ NOT NULL);
-- The Kanban column the person dragged an item to; it holds while the item's
-- fingerprint and its source's board status (source_status) are the ones they moved
-- (w.kanban).
CREATE TABLE board_moves (item_id TEXT PRIMARY KEY, board_column TEXT NOT NULL, fingerprint TEXT NOT NULL, set_at TIMESTAMPTZ NOT NULL, source_status TEXT);
-- When the person last did something the board remembers: updates_seen (Updates).
CREATE TABLE marks (name TEXT PRIMARY KEY, "at" TIMESTAMPTZ NOT NULL);
