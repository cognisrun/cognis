-- Ledger v3 (docs/specs/work-board-v2.md §1). A new board starts in this shape; a
-- 0.1 ledger reaches it through the `migrate` maintain step (migrate.sql).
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
  person_check TEXT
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
  fingerprint TEXT NOT NULL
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
CREATE TABLE sweeps (
  sweep_id TEXT PRIMARY KEY, mode TEXT NOT NULL, sources JSON NOT NULL, item_key TEXT,
  started_at TIMESTAMPTZ NOT NULL, finished_at TIMESTAMPTZ,
  coverage JSON, gaps JSON, new INTEGER, changed INTEGER, retired INTEGER
);
CREATE TABLE log ("at" TIMESTAMPTZ NOT NULL, key TEXT, actor TEXT NOT NULL, kind TEXT NOT NULL, text TEXT NOT NULL);
CREATE TABLE stage_items (
  sweep_id TEXT NOT NULL, source TEXT NOT NULL, key TEXT NOT NULL, system TEXT, kind TEXT, url TEXT,
  title TEXT, summary_md TEXT, status TEXT, owner TEXT, waiting_on TEXT, due_at TIMESTAMPTZ,
  priority INTEGER, last_verified_at TIMESTAMPTZ, evidence_line TEXT, thread TEXT, closes TEXT
);
CREATE TABLE stage_calendar (
  sweep_id TEXT NOT NULL, source TEXT NOT NULL, id TEXT NOT NULL, starts_at TIMESTAMPTZ,
  ends_at TIMESTAMPTZ, title TEXT, attendees JSON, url TEXT
);
CREATE TABLE stage_status (sweep_id TEXT NOT NULL, source TEXT NOT NULL, ok BOOLEAN NOT NULL, error TEXT);
CREATE TABLE status_lanes (kind TEXT NOT NULL, status TEXT NOT NULL, lane TEXT NOT NULL, final BOOLEAN NOT NULL DEFAULT false, PRIMARY KEY (kind, status));
INSERT INTO status_lanes (kind, status, lane, final) VALUES
  ('pr', 'draft', 'watch', false), ('pr', 'waiting_review', 'waiting', false),
  ('pr', 'changes_requested', 'needs_you', false), ('pr', 'approved_green', 'needs_you', false),
  ('pr', 'approved_failing', 'needs_you', false), ('pr', 'dirty_conflict', 'needs_you', false),
  ('pr', 'merged', 'done', true), ('pr', 'closed', 'done', true),
  ('review_request', 'requested', 'needs_you', false), ('review_request', 'submitted', 'done', true),
  ('issue', 'open', 'watch', false), ('issue', 'assigned_me', 'needs_you', false),
  ('issue', 'stale', 'needs_you', false), ('issue', 'in_progress', 'waiting', false),
  ('issue', 'closed', 'done', true),
  ('ask', 'unanswered', 'needs_you', false), ('ask', 'waiting_reply', 'waiting', false),
  ('ask', 'answered', 'done', true), ('ask', 'dropped', 'done', true),
  ('alert', 'firing_critical', 'needs_you', false), ('alert', 'firing_warning', 'watch', false),
  ('alert', 'resolved', 'done', true),
  ('meeting', 'prep_needed', 'needs_you', false), ('meeting', 'scheduled', 'watch', false),
  ('meeting', 'done', 'done', true),
  ('deploy', 'failed', 'needs_you', false), ('deploy', 'succeeded', 'watch', false);
