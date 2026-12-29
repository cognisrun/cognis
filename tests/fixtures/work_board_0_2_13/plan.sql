WITH settings AS (
  SELECT coalesce(max(value) FILTER (WHERE key = 'sources'), '[]') AS sources,
         TRY_CAST(max(value) FILTER (WHERE key = 'hours') AS JSON) AS hours,
         coalesce(max(value) FILTER (WHERE key = 'timezone'), 'UTC') AS zone
  FROM w.meta
),
src AS (
  SELECT s->>'id' AS id, s->>'label' AS label, s->>'system' AS system,
         s->'collect'->>'kind' AS kind, s->'collect'->>'ref' AS ref,
         s->'collect'->>'transform' AS transform,
         s->'collect'->'args' AS args,
         coalesce(s->>'key_prefix', (s->>'system') || ':') AS key_prefix,
         s->>'key_rule' AS key_rule,
         s->>'scope' AS scope,
         coalesce(TRY_CAST(s->>'delta_minutes' AS INTEGER), 30) AS delta,
         coalesce(TRY_CAST(s->>'cleanup' AS BOOLEAN), false) AS cleanup,
         CAST(coalesce(s->'kinds', '[]') AS VARCHAR) AS kinds
  FROM (SELECT unnest(from_json(settings.sources, '["json"]')) AS s FROM settings)
),
eff AS (
  SELECT CASE WHEN $mode = 'full' THEN 'full'
              WHEN j IS NOT NULL THEN coalesce(j->>'mode', 'full') ELSE 'delta' END AS mode,
         CASE WHEN $mode <> 'full' THEN request END AS request,
         CASE WHEN $mode <> 'full' THEN j->>'source' END AS only,
         CASE WHEN $mode <> 'full' THEN j->>'key' END AS item_key,
         CASE WHEN $mode <> 'full' AND (j->>'mode') = 'seed' THEN j->>'sweep_id' END AS seed_sweep
  -- A request stays until the sweep that took it merges (open records the sweep and
  -- counts the tries): a failed sweep leaves it for the next run, twice at most. One
  -- with a problem (w.sweep_request) never runs; the open step drops it.
  FROM (SELECT CASE WHEN taken THEN request END AS request, CASE WHEN taken THEN j END AS j
        FROM (SELECT max(request) AS request, max(j) AS j,
                     coalesce(bool_and(problem IS NULL AND coalesce(TRY_CAST(j->>'tries' AS INTEGER), 0) < 2), false) AS taken
              FROM w.sweep_request))
),
tried AS (
  SELECT src.id,
         max(sw.started_at) AS tried_at,
         max(sw.started_at) FILTER (WHERE list_contains(from_json(coalesce(sw.coverage, '[]'), '["varchar"]'), src.id)) AS ok_at
  -- A one-item refresh reads one key and a seed reads an export, not the source:
  -- neither makes the source due later nor moves its since cursor.
  FROM src LEFT JOIN w.sweeps sw ON list_contains(from_json(sw.sources, '["varchar"]'), src.id)
                                 AND sw.item_key IS NULL AND sw.mode <> 'seed'
  GROUP BY src.id
),
hours AS (
  -- Working hours in the setup's time zone: outside them a delta runs no agent (skill
  -- sources); program and feed sources keep their cadence, so signals stay current.
  SELECT coalesce(list_contains(from_json(hours->'days', '["integer"]'), isodow(t))
                  AND strftime(t, '%H:%M') >= (hours->>'start') AND strftime(t, '%H:%M') < (hours->>'end'), false) AS open
  FROM (SELECT hours, timezone(zone, now()) AS t FROM settings)
),
due AS (
  SELECT src.*, tried.ok_at AS since
  FROM src JOIN tried USING (id) JOIN eff ON true JOIN hours ON true
  WHERE src.kind IN ('program', 'feed', 'skill')
    AND CASE eff.mode
      WHEN 'full' THEN eff.only IS NULL OR src.id = eff.only
      WHEN 'item' THEN eff.only IS NULL OR src.id = eff.only
      WHEN 'seed' THEN false
      -- A minute of slack keeps a source due on the cron tick that ends its cadence.
      -- Skill sources need the agent: at most every 30 minutes, and only when their
      -- cadence asks for 30 minutes or less.
      ELSE CASE WHEN src.kind = 'skill'
        THEN hours.open AND src.delta <= 30 AND coalesce(tried.tried_at <= now() - INTERVAL 29 MINUTE, true)
        ELSE coalesce(tried.tried_at <= now() - (src.delta - 1) * INTERVAL 1 MINUTE, true) END
    END
),
-- The vocabulary of the due skill sources' kinds, one pair per line, for the
-- collecting agent's instructions; a kind's own line (what to read first, who is
-- its owner and waiting_on) comes before its pairs.
vocabulary AS (
  SELECT string_agg(line, chr(10) ORDER BY kind, n, status) AS text
  FROM (
    SELECT d.kind, 0 AS n, '' AS status, d.kind || ': ' || d.evidence AS line
    FROM w.kind_defs d WHERE d.evidence IS NOT NULL
    UNION ALL
    -- A family's collection rule (the preset's families.<family>.collect, the last
    -- preset's wins), such as what never counts as an update, before its kinds' lines.
    SELECT d.kind, -1, '', d.kind || ': ' || r.collect
    FROM w.kind_defs d
    JOIN (SELECT f.key AS family, arg_max(f.value->>'collect', p.i) AS collect
          FROM w.vocab_presets p, json_each(coalesce(p.preset->'families', '{}')) f
          WHERE (f.value->>'collect') IS NOT NULL GROUP BY 1) r ON r.family = d.family
    UNION ALL
    SELECT l.kind, 1, l.status,
           l.kind || '/' || l.status || ' -> ' || l.lane || coalesce(' (' || l.reason || ')', '') || ': ' || coalesce(l.definition, 'no definition')
    FROM w.lane_map l
  )
  WHERE kind IN (SELECT CAST(unnest(from_json(kinds, '["varchar"]')) AS VARCHAR) FROM due WHERE kind = 'skill')
)
SELECT
  (SELECT count(*) FROM due) + CASE WHEN eff.seed_sweep IS NOT NULL THEN 1 ELSE 0 END AS due,
  eff.mode AS mode,
  eff.request AS request,
  eff.item_key AS key,
  coalesce(eff.seed_sweep, 'sw_' || replace(CAST(uuid() AS VARCHAR), '-', '')) AS sweep_id,
  -- A seed reads the sources it staged rows for.
  CASE WHEN eff.seed_sweep IS NOT NULL
       THEN CAST(to_json(coalesce((SELECT list(DISTINCT source ORDER BY source) FROM w.staged WHERE sweep_id = eff.seed_sweep), [])) AS VARCHAR)
       ELSE CAST(to_json(coalesce((SELECT list(id ORDER BY id) FROM due), [])) AS VARCHAR) END AS sources,
  CAST(to_json(coalesce((SELECT list({'id': id, 'ref': ref, 'system': system, 'transform': transform, 'args': args, 'since': CAST(since AS VARCHAR)} ORDER BY id) FROM due WHERE kind = 'program'), [])) AS VARCHAR) AS programs,
  CAST(to_json(coalesce((SELECT list({'id': id, 'ref': ref, 'system': system} ORDER BY id) FROM due WHERE kind = 'feed'), [])) AS VARCHAR) AS feeds,
  CAST(to_json(coalesce((SELECT list({'id': id, 'label': label, 'skill': ref, 'system': system, 'key_prefix': key_prefix, 'key_rule': key_rule, 'scope': scope, 'kinds': kinds, 'cleanup': cleanup AND eff.mode = 'full', 'since': CAST(since AS VARCHAR)} ORDER BY id) FROM due WHERE kind = 'skill'), [])) AS VARCHAR) AS skills,
  (SELECT count(*) FROM due WHERE kind = 'skill') AS skill_count,
  coalesce((SELECT text FROM vocabulary), '') AS vocabulary
FROM eff
