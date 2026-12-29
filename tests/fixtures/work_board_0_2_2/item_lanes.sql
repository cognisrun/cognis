-- The lane of each item under the current vocabulary (lane_map) and the setup's
-- `owners`: a link whose pair maps to waiting needs the person when the person
-- owns it and it is their move, that is when its `waiting_on` is empty or one of
-- `owners`, or its kind/state is in `owner_statuses` (meta, a JSON list of
-- 'kind/status'); an own link waiting on someone else stays waiting (the same
-- rule as w.staged). An item takes the most urgent lane of its links (needs_you,
-- then waiting, then watch) and is done when every link is done. A link whose
-- kind/state pair is not in the vocabulary leaves its item without a lane. Items
-- without collected links (created by hand) have no row and keep their lane.
-- The merge moves items whose lane differs and the guard checks every item the
-- sweep writes against it.
CREATE OR REPLACE VIEW w.item_lanes AS
WITH cfg AS (
  SELECT coalesce(from_json(max(value) FILTER (WHERE key = 'owners'), '["varchar"]'), []) AS owners,
         coalesce(from_json(max(value) FILTER (WHERE key = 'owner_statuses'), '["varchar"]'), []) AS owner_statuses
  FROM meta
),
link_lane AS (
  SELECT k.item_id,
         CASE WHEN m.lane = 'waiting' AND list_contains(cfg.owners, k.owner)
                   AND (coalesce(k.waiting_on, '') = '' OR list_contains(cfg.owners, k.waiting_on)
                        OR list_contains(cfg.owner_statuses, k.kind || '/' || k.state))
              THEN 'needs_you' ELSE m.lane END AS lane
  FROM links k JOIN cfg ON true LEFT JOIN lane_map m ON m.kind = k.kind AND m.status = k.state
  -- A link added from a proposal has no state until its source's sweep reads it.
  WHERE k.source IS DISTINCT FROM 'proposal'
)
SELECT item_id AS id,
       CASE WHEN bool_or(lane IS NULL) THEN NULL
            ELSE ['needs_you', 'waiting', 'watch', 'done'][min(CASE lane WHEN 'needs_you' THEN 1 WHEN 'waiting' THEN 2 WHEN 'watch' THEN 3 ELSE 4 END)]
       END AS lane
FROM link_lane
GROUP BY item_id
