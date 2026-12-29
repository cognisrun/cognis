-- The lane each item belongs in under the current vocabulary (lane_map) and the
-- setup's `owners`: an item whose pair maps to waiting needs the person when the
-- person owns it and it is their move, that is when its `waiting_on` is empty or
-- one of `owners`, or its kind/status is in `owner_statuses` (meta, a JSON list of
-- 'kind/status'). An own item waiting on someone else stays waiting. The same
-- rule as w.staged; the merge moves items whose lane differs and the guard checks
-- every item the sweep writes against it. Items whose kind/status pair is not in
-- the vocabulary have no row.
CREATE OR REPLACE VIEW w.item_lanes AS
WITH cfg AS (
  SELECT coalesce(from_json(max(value) FILTER (WHERE key = 'owners'), '["varchar"]'), []) AS owners,
         coalesce(from_json(max(value) FILTER (WHERE key = 'owner_statuses'), '["varchar"]'), []) AS owner_statuses
  FROM meta
)
SELECT i.key,
       CASE WHEN l.lane = 'waiting' AND list_contains(cfg.owners, i.owner)
                 AND (coalesce(i.waiting_on, '') = '' OR list_contains(cfg.owners, i.waiting_on)
                      OR list_contains(cfg.owner_statuses, i.kind || '/' || i.status))
            THEN 'needs_you' ELSE l.lane END AS lane
FROM items i JOIN lane_map l ON l.kind = i.kind AND l.status = i.status JOIN cfg ON true
