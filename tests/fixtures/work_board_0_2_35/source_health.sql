-- Per source that a finished sweep read as a whole (the complete reads of plan.sql:
-- seeds read an export and item refreshes one key, so neither counts; an abandoned
-- sweep read nothing, so it does not count either):
-- ok_at, the last sweep that read it completely; gap_since, when it could not be
-- read at all (the first sweep after its last complete or partial read that read
-- nothing of it), or NULL; partial, whether its latest read was incomplete (it
-- reported an incomplete read and staged rows, sweeps.partial). Reads are ordered by
-- when they started: a sweep that started earlier and finished later is not newer.
-- The board dims the items of a source with a gap_since; a partial read shows on the
-- coverage line only.
-- checks: the named checks (sweeps.checks) its last complete read found for it, as
-- a JSON list of {check, source, count, keys}; [] when they found nothing.
-- paging: a paged read of the source (w.cursors) is still open; its reads so far count
-- as partial, never as a gap.
CREATE OR REPLACE VIEW w.source_health AS
WITH reads AS (
  SELECT source, started_at, finished_at, list_contains(covered, source) AS ok,
         NOT list_contains(covered, source) AND list_contains(part, source) AS partial, checks
  FROM (SELECT unnest(from_json(CAST(sources AS VARCHAR), '["varchar"]')) AS source, started_at, finished_at, checks,
               from_json(coalesce(CAST(coverage AS VARCHAR), '[]'), '["varchar"]') AS covered,
               from_json(coalesce(CAST(partial AS VARCHAR), '[]'), '["varchar"]') AS part
        FROM sweeps
        WHERE finished_at IS NOT NULL AND item_key IS NULL AND mode <> 'seed' AND abandoned IS NOT TRUE)
),
last_read AS (
  SELECT source, max(finished_at) FILTER (WHERE ok) AS ok_at,
         max(started_at) FILTER (WHERE ok OR partial) AS read_started,
         arg_max(partial, started_at) AS partial,
         arg_max(CAST(checks AS VARCHAR), started_at) FILTER (WHERE ok) AS checks
  FROM reads GROUP BY source
)
SELECT l.source, l.ok_at,
       (SELECT min(r.finished_at) FROM reads r
        WHERE r.source = l.source AND NOT r.ok AND NOT r.partial
          AND r.started_at > coalesce(l.read_started, TIMESTAMPTZ '1970-01-01 00:00:00+00')) AS gap_since,
       l.partial,
       CAST(to_json(list_filter(from_json(coalesce(l.checks, '[]'), '["json"]'),
                                c -> (c->>'source') = l.source)) AS JSON) AS checks,
       coalesce((SELECT c.cursor IS NOT NULL FROM cursors c WHERE c.source = l.source), false) AS paging
FROM last_read l
