-- How often each source of the setup is really read. Its next read, the pause after a
-- failed one (plan.sql) and when it counts as not read (source_health) all come from here.
-- minutes: the interval; quick: whether the quick sweep reads it, else only the morning
-- sweep does, on weekdays; retry: the first pause after a failed read, in minutes. A skill
-- source needs the agent, so it is read and tried again at most every 30 minutes, and by
-- the quick sweep only when its delta_minutes is 30 or less.
-- days, opens, closes: when it is read, in the setup's time zone (zone); days NULL: always.
CREATE OR REPLACE VIEW w.source_cadence AS
SELECT source, kind, kind <> 'skill' OR delta <= 30 AS quick,
       CASE WHEN kind <> 'skill' THEN delta WHEN delta <= 30 THEN 30 ELSE 1440 END AS minutes,
       CASE WHEN kind = 'skill' THEN 30 ELSE 5 END AS retry,
       CASE WHEN kind <> 'skill' THEN NULL WHEN delta <= 30 THEN from_json(hours->'days', '["integer"]') ELSE [1, 2, 3, 4, 5] END AS days,
       CASE WHEN delta <= 30 THEN hours->>'start' ELSE '00:00' END AS opens,
       CASE WHEN delta <= 30 THEN hours->>'end' ELSE '24:00' END AS closes, zone
FROM (SELECT s->>'id' AS source, s->'collect'->>'kind' AS kind, hours, zone,
             coalesce(TRY_CAST(s->>'delta_minutes' AS INTEGER), 30) AS delta
      FROM (SELECT unnest(from_json(sources, '["json"]')) AS s, hours, zone
            FROM (SELECT coalesce(max(value) FILTER (WHERE key = 'sources'), '[]') AS sources,
                         TRY_CAST(max(value) FILTER (WHERE key = 'hours') AS JSON) AS hours,
                         coalesce(max(value) FILTER (WHERE key = 'timezone'), 'UTC') AS zone
                  FROM meta)))
WHERE kind IN ('program', 'feed', 'skill');

-- Since when each source is in the setup (the settings write keeps it, cognis-package.json):
-- one nobody ever read counts from then. A board from before this table: from its first try.
CREATE TABLE IF NOT EXISTS w.source_added (source TEXT PRIMARY KEY, added_at TIMESTAMPTZ NOT NULL);
INSERT INTO w.source_added
SELECT c.source, coalesce((SELECT min(s.started_at) FROM w.sweeps s WHERE list_contains(from_json(CAST(s.sources AS VARCHAR), '["varchar"]'), c.source)), now())
FROM (SELECT DISTINCT source FROM w.source_cadence) c ON CONFLICT (source) DO NOTHING;

-- Per source of the setup, or that a sweep once tried to read as a whole (as plan.sql counts
-- reads: seeds read an export and item refreshes one key, so neither counts):
-- ok_at, the last sweep that read it completely; read_at, the last one that read any of
-- it; partial, whether its latest read was incomplete (it reported an incomplete read and
-- staged rows, sweeps.partial). Reads are ordered by when they started: a sweep that
-- started earlier and finished later is not newer. A sweep that stopped before its merge
-- (abandoned) read nothing.
-- overdue_at: when not having read it again is clearly late, whatever the reason, also
-- when nothing runs at all: three of its intervals (w.source_cadence) after read_at, at
-- least 30 minutes. Time is elapsed time; only the time in which the source is read counts,
-- so nights, weekends and clock changes make nothing late. It counts from when the source
-- was added while nobody has read it since. It depends on nothing but the ledger, so app
-- health caches it (health in cognis-package.json).
-- gap_since: since when it is not read, or NULL: it is overdue. One only the morning sweep
-- reads has a gap at once when a finished sweep could not read it, since the next try is a
-- day away. The board dims the items of such a source; a partial read shows on the
-- coverage line only.
-- checks: the named checks (sweeps.checks) its last complete read found for it, as
-- a JSON list of {check, source, count, keys}; [] when they found nothing.
-- paging: a paged read of the source (w.cursors) is still open; its pages so far count as
-- partial reads.
CREATE OR REPLACE VIEW w.source_health AS
WITH tried AS (
  SELECT DISTINCT source
  FROM (SELECT unnest(from_json(CAST(sources AS VARCHAR), '["varchar"]')) AS source
        FROM sweeps WHERE item_key IS NULL AND mode <> 'seed')
),
reads AS (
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
         max(finished_at) FILTER (WHERE ok OR partial) AS read_at,
         max(started_at) FILTER (WHERE ok OR partial) AS read_started,
         arg_max(partial, started_at) AS partial,
         arg_max(CAST(checks AS VARCHAR), started_at) FILTER (WHERE ok) AS checks
  FROM reads GROUP BY source
),
known AS (
  SELECT coalesce(c.source, t.source) AS source, l.ok_at, l.read_at, l.read_started, coalesce(l.partial, false) AS partial, l.checks,
         c.quick, c.days, c.opens, c.closes, c.zone, greatest(l.read_at, a.added_at) AS base,
         greatest(3 * c.minutes, 30) AS late
  FROM source_cadence c FULL JOIN tried t ON t.source = c.source
  LEFT JOIN last_read l ON l.source = t.source
  LEFT JOIN source_added a ON a.source = c.source
),
-- Five-minute steps of elapsed time after the last read, of which only those in which the
-- source is read count (their local start decides); 15 days at most.
counted AS (
  SELECT source, upto, row_number() OVER (PARTITION BY source ORDER BY upto) * 5 AS passed
  FROM (SELECT k.source, k.days, k.opens, k.closes, k.base + CAST(n + 1 AS INTEGER) * INTERVAL 5 MINUTE AS upto,
               timezone(k.zone, k.base + CAST(n AS INTEGER) * INTERVAL 5 MINUTE) AS t
        FROM (SELECT * FROM known WHERE days IS NOT NULL) k, range(0, 4320) r(n))
  WHERE list_contains(days, isodow(t)) AND strftime(t, '%H:%M') >= opens AND strftime(t, '%H:%M') < closes
),
overdue AS (
  SELECT k.*,
         CASE WHEN k.late IS NULL THEN NULL
              WHEN k.days IS NULL THEN k.base + k.late * INTERVAL 1 MINUTE
              ELSE coalesce((SELECT min(c.upto) FROM counted c WHERE c.source = k.source AND c.passed >= k.late),
                            k.base + INTERVAL 15 DAY) END AS overdue_at
  FROM known k
)
SELECT o.source, o.ok_at,
       CASE WHEN o.overdue_at <= now() THEN o.base
            WHEN NOT o.quick THEN
                 (SELECT min(r.finished_at) FROM reads r
                  WHERE r.source = o.source AND NOT r.ok AND NOT r.partial
                    AND r.started_at > coalesce(o.read_started, TIMESTAMPTZ '1970-01-01 00:00:00+00')) END AS gap_since,
       o.partial,
       CAST(to_json(list_filter(from_json(coalesce(o.checks, '[]'), '["json"]'),
                                c -> (c->>'source') = o.source)) AS JSON) AS checks,
       coalesce((SELECT c.cursor IS NOT NULL FROM cursors c WHERE c.source = o.source), false) AS paging,
       o.read_at, o.base, o.overdue_at
FROM overdue o
