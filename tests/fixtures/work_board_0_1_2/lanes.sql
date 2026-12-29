-- The effective kind/status -> lane vocabulary. status_lanes holds the package's
-- defaults and never changes; the setup's `lanes` (meta 'lanes', a JSON list of
-- {kind, status, lane}) adds pairs or overrides a default pair; when it lists one
-- pair twice, the later entry wins. Lane 'done' closes an item.
CREATE OR REPLACE VIEW w.lane_map AS
WITH custom AS (
  SELECT CAST(l->>'kind' AS VARCHAR) AS kind, CAST(l->>'status' AS VARCHAR) AS status,
         arg_max(CAST(l->>'lane' AS VARCHAR), i) AS lane
  FROM (SELECT unnest(a) AS l, generate_subscripts(a, 1) AS i
        FROM (SELECT from_json(value, '["json"]') AS a FROM meta WHERE key = 'lanes'))
  GROUP BY ALL
)
SELECT kind, status, lane FROM custom
UNION ALL
SELECT d.kind, d.status, d.lane FROM status_lanes d
WHERE NOT EXISTS (SELECT 1 FROM custom c WHERE c.kind = d.kind AND c.status = d.status)
