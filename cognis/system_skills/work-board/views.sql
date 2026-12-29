-- The board's other views (docs/specs/work-board-v2.md §16.5, §16.6).
--
-- w.kanban_live: every open piece of work (not signals, meetings or updates) in a
-- Kanban column (w.board_columns), with Today's focus fields (bucket 'done' for work
-- its focus left). The Board page reads w.kanban, the copy every write refreshes
-- (refresh.json). The column is, first, Done when the person marked it done (moving it
-- out of Done reopens it, move_column), or Ready once a reminder is due (reminders), unless
-- the person moved it since, or where the person dragged it while the item
-- and its source's board status are unchanged
-- (board_moves); then Done for finished work; then the item's own board status from its
-- source (attrs.board_status naming a column by id, label or alias), so the board
-- agrees with the team's; then Backlog for old work, so it never looks active: what
-- Today files under cleanup, or idle for curation.cleanup_after_days in any lane, unless
-- it is due within two days or the person set its priority or place; then its status's
-- column (lane_map); else the first column that is not Backlog, so no work falls off
-- the board.
-- Work finished more than 7 days ago (by the move, the person or the source) leaves
-- it; dropped work never shows, nor does what Today hides (bucket 'hidden': an item
-- the curation merged into another, a repeat, noise), so a duplicate shows once.
-- mine: the person owns it or it waits on them. moved:
-- its column or status changed in the last day. unowned: new in the last day and
-- nobody owns it. An item the merge closed as gone or expired (lanes.sql) is not shown.
-- board_idle_days: days since its last activity. kanban_until: the
-- next time moved, unowned, the Done window or due soon would change for this card (idle
-- days change at day starts, focus_state).
CREATE OR REPLACE VIEW w.kanban_live AS
WITH cols AS MATERIALIZED (
  -- One row per column id, also when a setup's board names an id twice.
  SELECT id, arg_min(label, position) AS label, min(position) AS position,
         arg_min(aliases, position) AS aliases
  FROM board_columns GROUP BY id
),
cfg AS (
  SELECT coalesce(from_json(max(value) FILTER (WHERE key = 'owners'), '["varchar"]'), []) AS owners,
         greatest(coalesce(TRY_CAST(TRY_CAST(max(value) FILTER (WHERE key = 'curation') AS JSON)->>'cleanup_after_days' AS INTEGER), 30), 1) AS old_days,
         (SELECT coalesce(arg_min(id, position) FILTER (WHERE id <> 'backlog'), arg_min(id, position)) FROM cols) AS first_column,
         (SELECT max(id) FILTER (WHERE id = 'done') FROM cols) AS done_column,
         (SELECT max(id) FILTER (WHERE id = 'backlog') FROM cols) AS backlog_column,
         (SELECT max(id) FILTER (WHERE id = 'ready') FROM cols) AS ready_column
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
         -- The person's say on an item; snoozed work is not in the focus rows.
         p.priority IS NULL AND p.place IS NULL AS ages,
         rm.item_id IS NOT NULL AND coalesce(mv.set_at <= rm."at", true) AS reminder_due
  FROM work wk
  LEFT JOIN lane_map m ON m.kind = wk.kind AND m.status = wk.status
  LEFT JOIN board_moves mv ON mv.item_id = wk.id AND mv.fingerprint = wk.fingerprint
    AND coalesce(mv.source_status, '') = coalesce(json_extract_string(wk.attrs, '$.board_status'), '')
  LEFT JOIN cols mc ON mc.id = mv.board_column
  LEFT JOIN named own ON own.name = lower(trim(json_extract_string(wk.attrs, '$.board_status')))
  LEFT JOIN cols sc ON sc.id = m.board_column
  LEFT JOIN prefs p ON p.item_id = wk.id
  LEFT JOIN reminders rm ON rm.item_id = wk.id AND rm."at" <= now()
  WHERE coalesce(wk.family, '') NOT IN ('signal', 'meeting', 'update')
    AND coalesce(wk.person_state, '') <> 'dropped'
    AND wk.bucket <> 'hidden'
    -- Closed because its source no longer has it or it aged out is not finished work,
    -- unless the person finished it or its reminder is due.
    AND (rm.item_id IS NOT NULL OR (wk.person_state = 'done' AND wk.fingerprint = wk.person_fingerprint) OR NOT (wk.lane = 'done' AND coalesce(wk.status, '') IN ('gone', 'expired')))
),
aged AS (
  SELECT b.*, coalesce(b.last_activity_at, b.updated_at, b.first_seen_at) AS active_at
  FROM base b
),
placed AS (
  SELECT b.*,
         CASE WHEN b.person_state = 'done' AND b.fingerprint = b.person_fingerprint THEN coalesce(cfg.done_column, cfg.first_column)
              WHEN b.reminder_due THEN coalesce(cfg.ready_column, cfg.first_column)
              ELSE coalesce(b.moved_column,
                            CASE WHEN b.lane = 'done' THEN cfg.done_column END,
                            b.own_column,
                            CASE WHEN b.bucket = 'cleanup'
                                   OR (b.ages AND b.lane <> 'done' AND date_diff('day', b.active_at, now()) >= cfg.old_days
                                       AND coalesce(b.due_at > now() + INTERVAL 2 DAY, true))
                                 THEN cfg.backlog_column END,
                            b.status_column, cfg.first_column) END AS board_column,
         list_contains(cfg.owners, b.owner) OR list_contains(cfg.owners, b.waiting_on) AS mine
  FROM aged b JOIN cfg ON true
),
finished AS (
  SELECT p.*,
         CASE WHEN p.person_state = 'done' AND p.fingerprint = p.person_fingerprint THEN coalesce(p.person_at, p.updated_at)
              WHEN p.moved_column = p.board_column THEN p.moved_at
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
         p.due_at - INTERVAL 2 DAY
       ], t -> t > now())) AS kanban_until
FROM finished p JOIN cols c ON c.id = p.board_column
WHERE p.board_column <> 'done' OR p.done_at > now() - INTERVAL 7 DAY;

CREATE OR REPLACE TABLE w.kanban_rows AS SELECT * FROM w.kanban_live;
CREATE OR REPLACE VIEW w.kanban AS SELECT * FROM kanban_rows;

-- w.updates: the stories of the last day and everything the person has not seen
-- since they last looked (marks 'updates_seen'), as long as the source has them. The curation merges several
-- updates of one group (attrs.group, or the area's group key) into the first
-- (merge_into); that story counts them, folds their titles and is as new as its
-- newest member. size: by the importance the curation gave (priority): hero for
-- urgent, large for high, compact for the rest.
CREATE OR REPLACE VIEW w.updates AS
WITH seen AS (SELECT max("at") AS seen_at FROM marks WHERE name = 'updates_seen'),
u AS (
  SELECT b.*, c.priority AS importance, g.merge_into,
         coalesce(b.group_key, json_extract_string(b.attrs, '$.group')) AS story_group
  FROM board_items b LEFT JOIN curation c ON c.item_id = b.id AND c.fingerprint = b.fingerprint
  LEFT JOIN merges g ON g.item_id = c.item_id AND g.fingerprint = c.fingerprint AND NOT g.lapsed
  WHERE b.family = 'update' AND coalesce(b.person_state, '') <> 'dropped'
    -- An update that left its source or aged out is no news.
    AND NOT b.retired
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

-- An item's log as a person reads it, in the board's language (meta 'language'). A sweep logs
-- `<lane> -> <lane> · <status>` whenever its source's row changed at all; where the lane stayed
-- and no other status with a name came, nothing changed for the person, so the entry is left out.
-- text never holds a code: a status shows by its label in the vocabulary (of the item's kind, else
-- the one name every kind gives it), and a code without a name is left out. The log itself keeps
-- what was written. who: empty for what a sweep read (the board's agent only copied it), else the
-- agent's name.
CREATE OR REPLACE VIEW w.item_history AS
WITH lang AS (SELECT CASE WHEN max(value) FILTER (WHERE key = 'language') = 'cs' THEN 'cs' ELSE 'en' END AS id FROM meta),
words AS (
  SELECT v.code, CASE lang.id WHEN 'cs' THEN v.cs ELSE v.en END AS word
  FROM (VALUES ('new', 'Added to the board', 'Přidáno na nástěnku'), ('done', 'Closed', 'Uzavřeno'),
    ('needs_you', 'Needs you', 'Čeká na vás'), ('waiting', 'Waiting on others', 'Čeká na ostatní'), ('watch', 'Watch', 'Sledovat'),
    ('top', 'Top', 'Nahoře'), ('next', 'Next up', 'Na řadě'), ('more', 'More', 'Další'),
    ('urgent', 'urgent', 'naléhavá'), ('high', 'high', 'vysoká'), ('normal', 'medium', 'střední'), ('low', 'low', 'nízká'),
    ('kept', 'kept', 'splněn'), ('broken', 'broken', 'nesplněn'), ('dropped', 'dropped', 'zrušen'),
    ('failed', 'failed', 'selhalo'), ('cancelled', 'cancelled', 'zrušeno')) v(code, en, cs), lang
),
names AS (
  SELECT m.kind, m.status, m.label, coalesce(json_extract_string(m.label, '$.' || lang.id), json_extract_string(m.label, '$.any'), json_extract_string(m.label, '$.en')) AS name
  FROM lane_map m, lang
),
shared AS (SELECT status, min(name) AS name FROM names GROUP BY 1 HAVING count(DISTINCT name) = 1),
said AS (
  SELECT l.key, l."at", l.kind, l.actor, l.text,
         replace(replace(regexp_replace(l.actor, '^.*:', ''), '_', ' '), '-', ' ') AS name,
         regexp_extract(l.text, '^([a-z_]+) -> ([a-z_]+) · (.+)$', ['from_lane', 'lane', 'status']) AS change,
         -- What the board and a watch write ends in, or for a promise names, one code.
         CASE WHEN l.kind = 'run' THEN regexp_extract(l.text, '^(.+?) [a-z_]+: ([a-z_]+)()$', ['before', 'code', 'after'])
              WHEN l.kind IN ('watch_met', 'watch_failed') THEN regexp_extract(l.text, '^(.+) · ([a-z_]+)()$', ['before', 'code', 'after'])
              WHEN l.kind = 'person' THEN regexp_extract(l.text, '^([^:]+) (top|next|more|watch|urgent|high|normal|low|kept|broken|dropped)(: .*)?$', ['before', 'code', 'after']) END AS part
  FROM log l WHERE l.key IS NOT NULL AND l.kind <> 'closed_seen'
),
steps AS (
  SELECT s.* EXCLUDE (change), nullif(change.from_lane, '') AS from_lane, nullif(change.lane, '') AS lane, nullif(change.status, '') AS status,
         lag(nullif(change.status, '')) OVER (PARTITION BY s.key, change.status = '' ORDER BY s."at") AS before
  FROM said s
)
SELECT s.key, s."at", s.kind, s.actor, s.from_lane, s.lane, s.status, m.label AS status_label,
       CASE WHEN s.status IS NOT NULL OR s.kind IN ('new', 'linked', 'merged') THEN NULL
            ELSE nullif(upper(left(s.name, 1)) || substr(s.name, 2), '') END AS who,
       CASE WHEN s.status IS NOT NULL
              THEN concat_ws(' · ', CASE WHEN s.from_lane <> s.lane THEN nullif(l.word, coalesce(m.name, h.name, '')) END, coalesce(m.name, h.name))
            WHEN s.kind = 'new' THEN l.word
            WHEN s.part.before <> '' AND s.kind = 'person' THEN s.part.before || ' ' || p.word || s.part.after
            WHEN s.part.before <> '' AND s.kind = 'run' THEN concat_ws(' · ', s.part.before, CASE WHEN s.part.code <> 'done' THEN p.word END)
            WHEN s.part.before <> '' THEN concat_ws(' · ', s.part.before, h.name)
            -- "item.create: Call back": the kind of the action is the board's own word.
            ELSE regexp_replace(s.text, '^[a-z]+\.[a-z_]+: ', '') END AS text
FROM steps s
LEFT JOIN items i ON i.id = s.key LEFT JOIN names m ON m.kind = i.kind AND m.status = s.status
LEFT JOIN shared h ON h.status = coalesce(s.status, s.part.code)
LEFT JOIN words l ON l.code = CASE WHEN s.kind = 'new' THEN 'new' ELSE s.lane END LEFT JOIN words p ON p.code = s.part.code
WHERE s.status IS NULL OR s.from_lane <> s.lane OR (s.before <> s.status AND coalesce(m.name, h.name) IS NOT NULL);

-- Every finished piece of agent work the board started on an item, newest result first by
-- finished_at (record_work keeps one row per work). It names its item by the item's title,
-- else the title of the source object it ran on, else the key, so work on an item that
-- closed, merged or left the board still reads. result: the agent's words without the
-- document line a conversation puts first. cut: the recorded text reached the length a run
-- keeps, so its end is only in the conversation. to_read: the result asks something of the
-- person or names a deadline (or was cut, so nobody knows) while the board shows no open item
-- for it any more (closed, merged, hidden or gone), and the person has not marked it as seen.
-- revision: which of its results this is (closing the work adds none); Seen holds for that one only.
CREATE OR REPLACE VIEW w.agent_runs AS
WITH said AS (
  SELECT r.*, trim(regexp_replace(coalesce(r.result_md, ''), '^Deliverable: \S+( \([^\n]*\))?(\n\n|$)', '')) AS result,
         coalesce(length(r.result_md) >= 2048, false) AS cut
  FROM runs r WHERE r.finished_at IS NOT NULL
),
placed AS (
  SELECT s.*, l.title AS link_title, l.url AS link_url, i.id AS item_id, i.title AS item_title,
         EXISTS (SELECT 1 FROM focus_rows f WHERE f.key = i.id AND f.bucket <> 'hidden') AS open
  FROM said s LEFT JOIN links l ON l.key = s.key LEFT JOIN items i ON i.id = coalesce(l.item_id, s.key)
)
SELECT p.work_id, p.key, p.verb, p.final_state AS state, p.finished_at, p.seen_at, p.result, p.cut, p.item_id, p.open, CASE WHEN p.verb = 'request' THEN nullif(trim(p.title), '') END AS asked, md5(coalesce(p.result_md, '')) AS revision,
       coalesce(p.item_title, p.link_title, p.key) AS title, p.link_url AS url,
       nullif(upper(left(a.name, 1)) || substr(a.name, 2), '') AS agent,
       -- Not a heading: that names a section, not what came out.
       trim(regexp_replace(coalesce(nullif(regexp_extract(p.result, '(?m)^[\s>*_-]*([^\s#>*_-].*)$', 1), ''), nullif(regexp_extract(p.result, '(?m)^[\s#>*_-]*([^\s#>*_-].*)$', 1), ''), ''), '[*_`]+', '', 'g')) AS first_line,
       p.final_state = 'done' AND p.seen_at IS NULL AND NOT p.open
         AND (p.cut OR regexp_matches(p.result,
           '(?im)\?\s*$|\b(deadline|overdue|due (by|on|at|today|tomorrow)|expir(es?|y|ing)|next steps?|action (needed|required)|(needs?|waiting for) (you|your)|you (need|should|must|have to)|please|before (\d|tomorrow|tonight|midnight|monday|tuesday|wednesday|thursday|friday|saturday|sunday)|by (\d|tomorrow|tonight|midnight|monday|tuesday|wednesday|thursday|friday|saturday|sunday)|decide|decision|urgent|as soon as possible)\b|termín|nejpozději|vyprší|další krok|je potřeba|potřebuješ|potřebujete|prosím|rozhodn|naléhav')) AS to_read
FROM placed p, LATERAL (SELECT replace(replace(regexp_replace(coalesce(p.agent, ''), '^.*:', ''), '_', ' '), '-', ' ') AS name) a;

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
