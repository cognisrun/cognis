-- The board's other views (docs/specs/work-board-v2.md §16.5, §16.6).
--
-- w.kanban: every open piece of work (not signals, meetings or updates) in a Kanban
-- column (w.board_columns). The column is, first, where the person dragged it while
-- the item and its source's board status are unchanged (board_moves); then the item's
-- own board status from its source (attrs.board_status naming a column by id or
-- label); then its status's column (lane_map); else done for finished work and the
-- first column for the rest, so no work falls off the board. Work finished more than
-- 7 days ago (by the move, the person or the source) leaves it; dropped work never
-- shows. mine: the person owns it or it waits on them. moved: its column or status
-- changed in the last day. unowned: new in the last day and nobody owns it.
-- idle_days: days since its last activity.
CREATE OR REPLACE VIEW w.kanban AS
WITH cfg AS (
  SELECT coalesce(from_json(max(value) FILTER (WHERE key = 'owners'), '["varchar"]'), []) AS owners FROM meta
),
named AS (
  SELECT id, lower(id) AS name FROM board_columns
  UNION
  SELECT c.id, lower(trim(l.value->>'$')) FROM board_columns c, json_each(c.label) l
  WHERE json_type(l.value) = 'VARCHAR'
),
base AS (
  SELECT b.*, mv.set_at AS moved_at,
         json_extract_string(b.attrs, '$.board_status') AS source_board_status,
         (SELECT min(c.id) FROM board_columns c WHERE c.id = mv.board_column) AS moved_column,
         (SELECT min(n.id) FROM named n WHERE n.name = lower(trim(json_extract_string(b.attrs, '$.board_status')))) AS own_column,
         (SELECT min(c.id) FROM board_columns c WHERE c.id = m.board_column) AS status_column,
         (SELECT min(c.id) FROM board_columns c WHERE c.id = 'done') AS done_column,
         (SELECT arg_min(c.id, c.position) FROM board_columns c) AS first_column
  FROM board_items b
  LEFT JOIN lane_map m ON m.kind = b.kind AND m.status = b.status
  LEFT JOIN board_moves mv ON mv.item_id = b.id AND mv.fingerprint = b.fingerprint
    AND coalesce(mv.source_status, '') = coalesce(json_extract_string(b.attrs, '$.board_status'), '')
  WHERE coalesce(b.family, '') NOT IN ('signal', 'meeting', 'update')
    AND coalesce(b.person_state, '') <> 'dropped'
),
placed AS (
  SELECT b.*,
         CASE WHEN b.person_state = 'done' AND b.fingerprint = b.person_fingerprint THEN coalesce(b.done_column, b.first_column)
              ELSE coalesce(b.moved_column, b.own_column, b.status_column,
                            CASE WHEN b.lane = 'done' THEN b.done_column END, b.first_column) END AS board_column,
         coalesce(b.last_activity_at, b.updated_at, b.first_seen_at) AS active_at
  FROM base b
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
       greatest(date_diff('day', p.active_at, now()), 0) AS idle_days,
       list_contains(cfg.owners, p.owner) OR list_contains(cfg.owners, p.waiting_on) AS mine,
       coalesce(p.moved_at > now() - INTERVAL 1 DAY, false) OR coalesce(p.updated_at > now() - INTERVAL 1 DAY, false)
         OR coalesce(p.source_updated_at > now() - INTERVAL 1 DAY, false) AS moved,
       p.first_seen_at > now() - INTERVAL 1 DAY AND coalesce(p.owner, '') = '' AS unowned
FROM finished p JOIN board_columns c ON c.id = p.board_column JOIN cfg ON true
WHERE p.board_column <> 'done' OR p.done_at > now() - INTERVAL 7 DAY;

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
