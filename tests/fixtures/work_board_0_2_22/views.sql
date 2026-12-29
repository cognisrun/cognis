-- The board's other views (docs/specs/work-board-v2.md §16.5, §16.6).
--
-- w.kanban_live: every open piece of work (not signals, meetings or updates) in a
-- Kanban column (w.board_columns), with Today's focus fields (bucket 'done' for work
-- its focus left). The Board page reads w.kanban, the copy every write refreshes
-- (refresh.json). The column is, first, where the
-- person dragged it while the item and its source's board status are unchanged
-- (board_moves); then Done for finished work; then Backlog for old work (what Today
-- files under cleanup, or idle as long as its status's backlog_after_days), so it
-- never looks active; then the item's own board status from its source
-- (attrs.board_status naming a column by id, label or alias); then its status's
-- column (lane_map); else the first column that is not Backlog, so no work falls off
-- the board.
-- Work finished more than 7 days ago (by the move, the person or the source) leaves
-- it; dropped work never shows, nor does what Today hides (bucket 'hidden': an item
-- the curation merged into another, a repeat, noise), so a duplicate shows once.
-- mine: the person owns it or it waits on them. moved:
-- its column or status changed in the last day. unowned: new in the last day and
-- nobody owns it. An item the merge closed as gone or expired (lanes.sql) is not shown.
-- board_idle_days: days since its last activity. kanban_until: the
-- next time moved, unowned or the Done window would change for this card.
CREATE OR REPLACE VIEW w.kanban_live AS
WITH cols AS MATERIALIZED (
  -- One row per column id, also when a setup's board names an id twice.
  SELECT id, arg_min(label, position) AS label, min(position) AS position,
         arg_min(aliases, position) AS aliases
  FROM board_columns GROUP BY id
),
cfg AS (
  SELECT coalesce(from_json(max(value) FILTER (WHERE key = 'owners'), '["varchar"]'), []) AS owners,
         (SELECT coalesce(arg_min(id, position) FILTER (WHERE id <> 'backlog'), arg_min(id, position)) FROM cols) AS first_column,
         (SELECT max(id) FILTER (WHERE id = 'done') FROM cols) AS done_column,
         (SELECT max(id) FILTER (WHERE id = 'backlog') FROM cols) AS backlog_column
  FROM meta
),
named AS (
  -- A name two columns share is the one's whose id it is, then label, then alias;
  -- within one of these, the first column's.
  SELECT name, arg_min(id, tier * 1000 + position) AS id FROM (
    SELECT id, position, 0 AS tier, lower(id) AS name FROM cols
    UNION ALL
    SELECT c.id, c.position, 1, lower(trim(l.value->>'$')) FROM cols c, json_each(c.label) l WHERE json_type(l.value) = 'VARCHAR'
    UNION ALL
    SELECT id, position, 2, lower(trim(unnest(aliases))) FROM cols
  ) GROUP BY name
),
fo AS MATERIALIZED (SELECT * FROM board_focus),
work AS (
  SELECT * FROM fo
  UNION ALL BY NAME
  SELECT b.*, 'done' AS bucket FROM board_items b WHERE b.id NOT IN (SELECT key FROM fo)
),
base AS (
  SELECT wk.*, mv.set_at AS moved_at, mc.id AS moved_column, own.id AS own_column, sc.id AS status_column,
         m.backlog_after_days
  FROM work wk
  LEFT JOIN lane_map m ON m.kind = wk.kind AND m.status = wk.status
  LEFT JOIN board_moves mv ON mv.item_id = wk.id AND mv.fingerprint = wk.fingerprint
    AND coalesce(mv.source_status, '') = coalesce(json_extract_string(wk.attrs, '$.board_status'), '')
  LEFT JOIN cols mc ON mc.id = mv.board_column
  LEFT JOIN named own ON own.name = lower(trim(json_extract_string(wk.attrs, '$.board_status')))
  LEFT JOIN cols sc ON sc.id = m.board_column
  WHERE coalesce(wk.family, '') NOT IN ('signal', 'meeting', 'update')
    AND coalesce(wk.person_state, '') <> 'dropped'
    AND wk.bucket <> 'hidden'
    -- Closed because its source no longer has it or it aged out is not finished work.
    AND NOT (wk.lane = 'done' AND coalesce(wk.status, '') IN ('gone', 'expired'))
),
aged AS (
  SELECT b.*, coalesce(b.last_activity_at, b.updated_at, b.first_seen_at) AS active_at
  FROM base b
),
placed AS (
  SELECT b.*,
         CASE WHEN b.person_state = 'done' AND b.fingerprint = b.person_fingerprint THEN coalesce(cfg.done_column, cfg.first_column)
              ELSE coalesce(b.moved_column,
                            CASE WHEN b.lane = 'done' THEN cfg.done_column END,
                            CASE WHEN b.bucket = 'cleanup'
                                   OR b.active_at <= now() - b.backlog_after_days * INTERVAL 1 DAY
                                 THEN cfg.backlog_column END,
                            b.own_column, b.status_column, cfg.first_column) END AS board_column,
         list_contains(cfg.owners, b.owner) OR list_contains(cfg.owners, b.waiting_on) AS mine
  FROM aged b JOIN cfg ON true
),
finished AS (
  SELECT p.*,
         CASE WHEN p.moved_column = p.board_column THEN p.moved_at
              WHEN p.person_state = 'done' AND p.fingerprint = p.person_fingerprint THEN coalesce(p.person_at, p.updated_at)
              -- When the source says it changed, not when a sweep first noticed.
              ELSE coalesce(p.source_updated_at, p.last_activity_at, p.updated_at, p.last_seen_at) END AS done_at
  FROM placed p
)
SELECT p.*, c.position AS column_position,
       greatest(date_diff('day', p.active_at, now()), 0) AS board_idle_days,
       coalesce(p.moved_at > now() - INTERVAL 1 DAY, false) OR coalesce(p.updated_at > now() - INTERVAL 1 DAY, false)
         OR coalesce(p.source_updated_at > now() - INTERVAL 1 DAY, false) AS moved,
       p.first_seen_at > now() - INTERVAL 1 DAY AND coalesce(p.owner, '') = '' AS unowned,
       list_min(list_filter([
         p.moved_at + INTERVAL 1 DAY, p.updated_at + INTERVAL 1 DAY, p.source_updated_at + INTERVAL 1 DAY,
         p.first_seen_at + INTERVAL 1 DAY,
         CASE WHEN p.board_column = 'done' THEN p.done_at + INTERVAL 7 DAY END,
         p.active_at + p.backlog_after_days * INTERVAL 1 DAY
       ], t -> t > now())) AS kanban_until
FROM finished p JOIN cols c ON c.id = p.board_column
WHERE p.board_column <> 'done' OR p.done_at > now() - INTERVAL 7 DAY;

CREATE OR REPLACE TABLE w.kanban_rows AS SELECT * FROM w.kanban_live;
CREATE OR REPLACE VIEW w.kanban AS SELECT * FROM kanban_rows;

-- w.updates: the stories of the last day and everything the person has not seen
-- since they last looked (marks 'updates_seen'). The curation merges several
-- updates of one group (attrs.group, or the area's group key) into the first
-- (merge_into); that story counts them, folds their titles and is as new as its
-- newest member. size: by the importance the curation gave (priority): hero for
-- urgent, large for high, compact for the rest.
CREATE OR REPLACE VIEW w.updates AS
WITH seen AS (SELECT max("at") AS seen_at FROM marks WHERE name = 'updates_seen'),
u AS (
  SELECT b.*, c.priority AS importance, c.merge_into,
         coalesce(b.group_key, json_extract_string(b.attrs, '$.group')) AS story_group
  FROM board_items b LEFT JOIN curation c ON c.item_id = b.id AND c.fingerprint = b.fingerprint
  WHERE b.family = 'update' AND coalesce(b.person_state, '') <> 'dropped'
),
step AS (
  -- Where an update merges to (a merge into a missing update stands alone).
  SELECT u.id, CASE WHEN u.merge_into IS NOT NULL AND u.merge_into <> u.id AND u.merge_into IN (SELECT id FROM u)
                    THEN u.merge_into ELSE u.id END AS next
  FROM u
),
member AS (
  -- Each update and the story it belongs to: merges followed to their lead (a chain
  -- of merges is one story), up to four steps.
  SELECT u.*, s4.next AS story
  FROM u JOIN step s1 ON s1.id = u.id JOIN step s2 ON s2.id = s1.next
  JOIN step s3 ON s3.id = s2.next JOIN step s4 ON s4.id = s3.next
),
story AS (
  SELECT m.story, count(*) AS n, max(m.first_seen_at) AS newest_at,
         list(m.title ORDER BY m.first_seen_at) FILTER (WHERE m.id <> m.story) AS titles
  FROM member m GROUP BY 1
)
SELECT u.*, st.n AS story_count, coalesce(st.titles, []) AS folded_titles, st.newest_at,
       CASE WHEN u.importance = 'urgent' THEN 'hero'
            WHEN u.importance = 'high' THEN 'large'
            ELSE 'compact' END AS size,
       s.seen_at IS NULL OR st.newest_at > s.seen_at AS unseen
FROM u JOIN story st ON st.story = u.id JOIN seen s ON true
WHERE st.newest_at > now() - INTERVAL 1 DAY OR s.seen_at IS NULL OR st.newest_at > s.seen_at;

-- What the stored focus was computed from: the settings and the package's SQL (the
-- *_digest rows), not a sweep request. A change means the stored focus is stale.
CREATE OR REPLACE VIEW w.focus_config AS
SELECT md5(coalesce(string_agg(key || '=' || coalesce(value, ''), '|' ORDER BY key), '')) AS config
FROM meta WHERE key <> 'request';

-- When the stored focus was refreshed and until when it holds: the next time a time
-- rule changes a row (focus bucket_until, kanban_until), a snooze ends, or a day
-- starts (in UTC and in the board's time zone; idle days, working days). The sweep's
-- precheck refreshes it when that time has passed or the settings changed.
CREATE OR REPLACE VIEW w.focus_state_live AS
WITH zone AS (SELECT coalesce(max(value) FILTER (WHERE key = 'timezone'), 'UTC') AS name FROM meta)
SELECT now() AS refreshed_at,
       list_min(list_filter([
         (SELECT min(bucket_until) FROM focus_rows),
         (SELECT min(kanban_until) FROM kanban_rows),
         (SELECT min(snoozed_until) FROM items WHERE snoozed_until > now()),
         timezone('UTC', CAST(CAST(timezone('UTC', now()) AS DATE) + 1 AS TIMESTAMP)),
         (SELECT timezone(name, CAST(CAST(timezone(name, now()) AS DATE) + 1 AS TIMESTAMP)) FROM zone)
       ], t -> t > now())) AS until,
       (SELECT config FROM focus_config) AS config;

CREATE OR REPLACE TABLE w.focus_state AS SELECT * FROM w.focus_state_live;
