WITH settings AS (
  SELECT coalesce(max(value) FILTER (WHERE key = 'sources'), '[]') AS sources FROM w.meta
),
src AS (
  SELECT s->>'id' AS id, s->>'label' AS label, s->>'system' AS system,
         s->'collect'->>'kind' AS kind, s->'collect'->>'ref' AS ref,
         s->'collect'->>'transform' AS transform,
         s->'collect'->'args' AS args,
         coalesce(s->>'key_prefix', (s->>'system') || ':') AS key_prefix,
         s->>'key_rule' AS key_rule,
         s->>'scope' AS scope,
         coalesce(TRY_CAST(s->>'cleanup' AS BOOLEAN), false) AS cleanup,
         least(greatest(coalesce(TRY_CAST(s->>'pages' AS INTEGER), 10), 1), 50) AS pages,
         CAST(coalesce(s->'kinds', '[]') AS VARCHAR) AS kinds,
         s->'activity' AS activity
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
attempts AS (
  SELECT src.id, sw.started_at,
         list_contains(from_json(coalesce(sw.coverage, '[]'), '["varchar"]'), src.id) AS ok,
         -- It read something (a part, a page), or a sweep of the other schedule is
         -- reading it now, which takes at most 30 minutes. An unfinished sweep of this
         -- schedule has stopped: it runs one at a time (sweep.json, open).
         list_contains(from_json(coalesce(sw.partial, '[]'), '["varchar"]'), src.id)
           OR (sw.finished_at IS NULL AND coalesce(sw.run, $mode) <> $mode AND sw.started_at > now() - INTERVAL 30 MINUTE) AS reading
  -- A one-item refresh reads one key and a seed reads an export, not the source:
  -- neither makes the source due later nor moves its since cursor.
  FROM src LEFT JOIN w.sweeps sw ON list_contains(from_json(sw.sources, '["varchar"]'), src.id)
                                 AND sw.item_key IS NULL AND sw.mode <> 'seed'
),
last_read AS (
  SELECT id, max(started_at) FILTER (WHERE ok) AS ok_at,
         max(started_at) FILTER (WHERE ok OR reading) AS read_at
  FROM attempts GROUP BY id
),
-- A sweep that stopped or could not read the source is no read of it: the source is due
-- again after a pause, in minutes, that starts at its retry and grows with each such
-- attempt up to its interval (w.source_cadence), at most 30. It is never under 4, so the
-- scheduler's own quick retry of a failed run finds nothing due.
tried AS (
  SELECT r.*, f.failed_at,
         greatest(least(c.minutes, 30, c.retry * pow(2, least(f.failures, 10) - 1)) - 1, 4) AS pause,
         -- Whether a quick sweep reads it now: outside its hours it runs no agent.
         (c.days IS NULL OR coalesce(list_contains(c.days, isodow(timezone(c.zone, now())))
           AND strftime(timezone(c.zone, now()), '%H:%M') >= c.opens AND strftime(timezone(c.zone, now()), '%H:%M') < c.closes, false)) AS open,
         c.minutes
  FROM last_read r JOIN w.source_cadence c ON c.source = r.id
  LEFT JOIN (SELECT a.id, max(a.started_at) AS failed_at, count(*) AS failures
             FROM attempts a JOIN last_read l ON l.id = a.id
             WHERE a.started_at > coalesce(l.read_at, TIMESTAMPTZ '1970-01-01 00:00:00+00')
             GROUP BY a.id) f ON f.id = r.id
),
-- A paged read (w.cursors): while its cursor is open the next sweep of the source, a
-- full one too, continues it with the since and read mode it started with; once the
-- paged read finished and is the source's latest complete read, the next one reads
-- changes from when the paged read started, so nothing that changed meanwhile is lost.
-- When the source is asked for something else than its cursor was (asked), the read starts
-- again from its first page, with the same since and read mode: pages read under two
-- scopes are no complete read of either, and the source may refuse the old cursor.
-- A one-item refresh never continues one.
asked AS (
  SELECT id AS source, md5(CAST(to_json([kind, ref, CAST(args AS VARCHAR), key_prefix, key_rule, scope, kinds]) AS VARCHAR)) AS scope FROM src
),
due AS (
  SELECT src.*, asked.scope AS asked,
         CASE WHEN eff.mode <> 'item' AND c.scope = asked.scope THEN c.cursor END AS cursor,
         CASE WHEN eff.mode = 'item' THEN tried.ok_at
              WHEN c.cursor IS NOT NULL THEN c.since
              WHEN c.completed_at IS NOT NULL AND c.completed_at >= tried.ok_at THEN least(c.started_at, tried.ok_at)
              ELSE tried.ok_at END AS since,
         CASE WHEN eff.mode <> 'item' AND c.cursor IS NOT NULL THEN c.read ELSE eff.mode END AS read
  FROM src JOIN tried USING (id) JOIN asked ON asked.source = src.id JOIN eff ON true
  LEFT JOIN w.cursors c ON c.source = src.id
  WHERE CASE eff.mode
      WHEN 'full' THEN eff.only IS NULL OR src.id = eff.only
      WHEN 'item' THEN eff.only IS NULL OR src.id = eff.only
      WHEN 'seed' THEN false
      -- A minute of slack keeps a source due on the cron tick that ends its cadence.
      ELSE tried.open AND coalesce(tried.read_at <= now() - (tried.minutes - 1) * INTERVAL 1 MINUTE, true)
           AND coalesce(epoch(now() - tried.failed_at) >= tried.pause * 60, true)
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
    -- Statuses only the merge writes (lanes.sql) are no collector's to stage.
    WHERE l.status NOT IN ('gone', 'expired')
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
  CAST(to_json(coalesce((SELECT list({'id': id, 'label': label, 'skill': ref, 'system': system, 'key_prefix': key_prefix, 'key_rule': key_rule, 'scope': scope, 'kinds': kinds, 'cleanup': cleanup AND eff.mode = 'full', 'since': CAST(since AS VARCHAR), 'read': read, 'cursor': cursor, 'pages': pages,
    -- Updates expire by age (curation.update_expire_days), so a full or first read of them
    -- goes back only that far; every other kind has no date limit there.
    'updates_since': CASE WHEN EXISTS (SELECT 1 FROM w.kind_defs d WHERE d.family = 'update' AND list_contains(from_json(kinds, '["varchar"]'), d.kind))
      THEN CAST(CASE WHEN read = 'full' OR since IS NULL
                     THEN now() - coalesce(TRY_CAST(TRY_CAST((SELECT value FROM w.meta WHERE key = 'curation') AS JSON)->>'update_expire_days' AS INTEGER), 7) * INTERVAL 1 DAY
                     ELSE since END AS VARCHAR) END,
    -- A full sweep also reads what the person did there (recap.sql), at most 3 ranges;
    -- nothing when no day is left to read.
    'activity': CASE WHEN eff.mode = 'full' AND EXISTS (SELECT 1 FROM w.activity_wanted a WHERE a.source = due.id) THEN activity->>'what' END,
    'activity_parts': CASE WHEN eff.mode = 'full' THEN from_json(activity->'parts', '["varchar"]') END,
    'activity_spaces': CASE WHEN eff.mode = 'full' THEN from_json(activity->'spaces', '["varchar"]') END,
    'days': CASE WHEN eff.mode = 'full' THEN (SELECT list([CAST(a.from_day AS VARCHAR), CAST(a.to_day AS VARCHAR)] ORDER BY a.n) FROM w.activity_wanted a WHERE a.source = due.id AND a.n <= 3) END} ORDER BY id) FROM due WHERE kind = 'skill'), [])) AS VARCHAR) AS skills,
  -- How each due source is read (its cursor, since and read mode) and which revision
  -- of its paged read (w.cursors.updated_at) that was. The merge moves the cursor only
  -- while it is still that revision, keeps a new cursor with this since and mode, and
  -- counts a read of a revision another sweep changed meanwhile as partial. A program
  -- source's fixed args.mode wins over the sweep's (collect.py), so it is the read; with
  -- a fixed args.since it reads only changes, with a fixed args.key one item.
  -- scope says what was asked for: a full read asked for something else than the last one
  -- may close many items at once (merge.json, merge_held).
  CAST(to_json(coalesce((SELECT list({'id': d.id, 'cursor': d.cursor, 'since': CAST(d.since AS VARCHAR), 'read': CASE WHEN d.kind = 'program' AND json_type(d.args, '$.key') IS NOT NULL THEN 'item' WHEN d.kind = 'program' AND json_type(d.args, '$.since') IS NOT NULL THEN 'delta' WHEN d.kind = 'program' AND json_type(d.args, '$.mode') IS NOT NULL THEN json_extract_string(d.args, '$.mode') ELSE d.read END, 'rev': CAST(c.updated_at AS VARCHAR), 'scope': d.asked} ORDER BY d.id) FROM due d LEFT JOIN w.cursors c ON c.source = d.id), [])) AS VARCHAR) AS reads,
  (SELECT count(*) FROM due WHERE kind = 'skill') AS skill_count,
  -- Only a full read may close items; the sweep reads with the profile for full reads
  -- when at least one skill source is read that way.
  (SELECT count(*) FROM due WHERE kind = 'skill' AND read = 'full') AS full_reads,
  coalesce((SELECT text FROM vocabulary), '') AS vocabulary,
  -- The stored focus is stale: a time rule changed a row since it was refreshed, the
  -- settings did (w.focus_state_live), or it is older than 30 minutes (or claims a
  -- later time), so stored rows a writer changed by hand last at most that long. The
  -- sweep refreshes it first.
  -- A sweep or curation that committed without its refresh step (it stopped between
  -- them) left newer items or judgements than the stored focus.
  coalesce((SELECT bool_or(s.until <= now() OR s.config IS DISTINCT FROM (SELECT config FROM w.focus_config)
                           OR NOT coalesce(s.refreshed_at BETWEEN now() - INTERVAL 30 MINUTE AND now(), false)
                           OR (SELECT max(swept_at) FROM w.items) > s.refreshed_at
                           OR (SELECT max(curated_at) FROM w.curation) > s.refreshed_at)
            FROM w.focus_state s), true) AS refresh
FROM eff
