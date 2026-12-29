-- The lane each item belongs in under the current vocabulary (lane_map) and the
-- setup's `owners`: an item waiting on others whose owner is the person needs the
-- person. The same rule as w.staged; the merge moves items whose lane differs and
-- the guard checks every item the sweep writes against it. Items whose kind/status
-- pair is not in the vocabulary have no row.
CREATE OR REPLACE VIEW w.item_lanes AS
WITH cfg AS (
  SELECT coalesce(from_json(max(value) FILTER (WHERE key = 'owners'), '["varchar"]'), []) AS owners
  FROM meta
)
SELECT i.key,
       CASE WHEN l.lane = 'waiting' AND list_contains(cfg.owners, i.owner) THEN 'needs_you' ELSE l.lane END AS lane
FROM items i JOIN lane_map l ON l.kind = i.kind AND l.status = i.status JOIN cfg ON true
