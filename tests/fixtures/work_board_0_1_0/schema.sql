CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE items (
  key TEXT PRIMARY KEY,
  system TEXT NOT NULL,
  kind TEXT NOT NULL,
  url TEXT,
  title TEXT NOT NULL,
  summary_md TEXT,
  lane TEXT NOT NULL,
  status TEXT NOT NULL,
  owner TEXT,
  waiting_on TEXT,
  due_at TIMESTAMPTZ,
  priority INTEGER,
  person_state TEXT,
  person_fingerprint TEXT,
  snoozed_until TIMESTAMPTZ,
  journal_item_id TEXT,
  first_seen_at TIMESTAMPTZ NOT NULL,
  last_seen_at TIMESTAMPTZ NOT NULL,
  last_verified_at TIMESTAMPTZ,
  fingerprint TEXT NOT NULL,
  sweep_id TEXT NOT NULL,
  source TEXT NOT NULL,
  swept_at TIMESTAMPTZ NOT NULL,
  sweep_check TEXT NOT NULL,
  person_at TIMESTAMPTZ,
  person_check TEXT
);
-- "at" is a DuckDB keyword: quote it in DDL and unqualified references, or qualify it (l.at).
CREATE TABLE evidence (key TEXT NOT NULL, source TEXT NOT NULL, url TEXT, "at" TIMESTAMPTZ NOT NULL, line TEXT);
CREATE TABLE runs (
  work_id TEXT PRIMARY KEY, key TEXT NOT NULL, verb TEXT NOT NULL, agent TEXT,
  started_at TIMESTAMPTZ, final_state TEXT, result_md TEXT, result_ref TEXT, finished_at TIMESTAMPTZ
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
  priority INTEGER, last_verified_at TIMESTAMPTZ, evidence_line TEXT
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
