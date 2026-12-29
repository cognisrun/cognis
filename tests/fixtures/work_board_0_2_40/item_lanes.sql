-- The lane of each item under the current vocabulary (lane_map) and the setup's
-- `owners`, with the reason a needs_you item is the person's move (w.reasons). A link
-- whose pair maps to waiting needs the person when the person owns it and it is
-- their move: it waits on one of `owners` (requested_of_me), its kind/state is in
-- `owner_statuses` (meta, a JSON list of 'kind/status'; ready), or it waits on nobody
-- and has had no activity for curation.request_reviewer_after_days working days
-- (chase: ask someone or chase). An own link waiting on someone named stays
-- waiting. An own link whose status is unknown (its evidence could not be read) and
-- that maps to watch needs the person after as many working days without activity
-- (unreadable). The same rules are in w.staged. An item takes the most urgent lane of its
-- links (needs_you, then waiting, then watch) and the weightiest reason of its
-- needs_you links, and is done when every link is done. A link whose kind/state
-- pair is not in the vocabulary leaves its item without a lane. Items without
-- collected links (created by hand) have no row and keep their lane. The merge moves
-- items whose lane differs and the guard checks every item the sweep writes against it.
CREATE OR REPLACE VIEW w.item_lanes AS
WITH cfg AS (
  SELECT coalesce(from_json(max(value) FILTER (WHERE key = 'owners'), '["varchar"]'), []) AS owners,
         coalesce(from_json(max(value) FILTER (WHERE key = 'owner_statuses'), '["varchar"]'), []) AS owner_statuses,
         coalesce(TRY_CAST(TRY_CAST(max(value) FILTER (WHERE key = 'curation') AS JSON)->>'request_reviewer_after_days' AS INTEGER), 2) AS chase_days
  FROM meta
),
link AS (
  SELECT k.item_id, m.lane AS mapped, m.reason AS mapped_reason, k.waiting_on, k.kind, k.state,
         list_contains(cfg.owners, k.owner) AS mine,
         list_contains(cfg.owners, k.waiting_on) AS on_me,
         list_contains(cfg.owner_statuses, k.kind || '/' || k.state) AS owner_status,
         -- Working days (Monday to Friday) since the link's last activity, up to 60.
         len(list_filter(range(0, least(greatest(date_diff('day', coalesce(k.last_activity_at, k.updated_at, k.first_seen_at), now()), 0), 60)),
                         x -> isodow(coalesce(k.last_activity_at, k.updated_at, k.first_seen_at) + x * INTERVAL 1 DAY) < 6)) AS idle_days,
         cfg.chase_days
  FROM links k JOIN cfg ON true LEFT JOIN lane_map m ON m.kind = k.kind AND m.status = k.state
  -- A link added from a proposal has no state until its source's sweep reads it.
  WHERE k.source IS DISTINCT FROM 'proposal'
),
link_lane AS (
  SELECT item_id,
         CASE WHEN mapped = 'waiting' AND mine AND (on_me OR owner_status
                   OR (coalesce(waiting_on, '') = '' AND idle_days >= chase_days))
              THEN 'needs_you'
              WHEN mapped = 'watch' AND state = 'unknown' AND mine AND idle_days >= chase_days THEN 'needs_you'
              ELSE mapped END AS lane,
         CASE WHEN mapped = 'needs_you' THEN mapped_reason
              WHEN mapped = 'waiting' AND mine AND on_me THEN 'requested_of_me'
              WHEN mapped = 'waiting' AND mine AND owner_status THEN coalesce(mapped_reason, 'ready')
              WHEN mapped = 'waiting' AND mine AND coalesce(waiting_on, '') = '' AND idle_days >= chase_days THEN 'chase'
              WHEN mapped = 'watch' AND state = 'unknown' AND mine AND idle_days >= chase_days THEN 'unreadable'
         END AS reason
  FROM link
)
SELECT l.item_id AS id,
       CASE WHEN bool_or(l.lane IS NULL) THEN NULL
            ELSE ['needs_you', 'waiting', 'watch', 'done'][min(CASE l.lane WHEN 'needs_you' THEN 1 WHEN 'waiting' THEN 2 WHEN 'watch' THEN 3 ELSE 4 END)]
       END AS lane,
       arg_max(l.reason, r.weight) FILTER (WHERE l.lane = 'needs_you') AS reason
FROM link_lane l LEFT JOIN reasons r ON r.reason = l.reason
GROUP BY l.item_id
