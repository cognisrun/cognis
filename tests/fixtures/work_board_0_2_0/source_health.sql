-- Per source that a finished sweep read as a whole (the complete reads of plan.sql:
-- seeds read an export and item refreshes one key, so neither counts):
-- ok_at, the last sweep that read it completely, and gap_since, when its current
-- gap began (the first sweep after ok_at that could not read it), or NULL when its
-- latest read succeeded. The board dims the items of a source with a gap_since.
CREATE OR REPLACE VIEW w.source_health AS
WITH reads AS (
  SELECT source, finished_at, list_contains(covered, source) AS ok
  FROM (SELECT unnest(from_json(CAST(sources AS VARCHAR), '["varchar"]')) AS source, finished_at,
               from_json(coalesce(CAST(coverage AS VARCHAR), '[]'), '["varchar"]') AS covered
        FROM sweeps WHERE finished_at IS NOT NULL AND item_key IS NULL AND mode <> 'seed')
),
last_ok AS (
  SELECT source, max(finished_at) FILTER (WHERE ok) AS ok_at FROM reads GROUP BY source
)
SELECT l.source, l.ok_at,
       (SELECT min(r.finished_at) FROM reads r
        WHERE r.source = l.source AND NOT r.ok
          AND r.finished_at > coalesce(l.ok_at, TIMESTAMPTZ '1970-01-01 00:00:00+00')) AS gap_since
FROM last_ok l
