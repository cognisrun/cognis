-- The stage rows as plain text, without the vocabulary: what the merge needs to
-- choose and delete rows. w.staged evaluates the whole vocabulary on every read, so
-- the merge reads it once.
CREATE OR REPLACE VIEW w.stage_rows AS
WITH n AS (
  SELECT rowid AS rid,
         list_transform(
            [sweep_id, source, key, system, kind, url, title, summary_md, status, owner, waiting_on, evidence_line, thread, closes, last_actor, last_comment],
           x -> CASE WHEN json_type(TRY_CAST(x AS JSON)) IN ('VARCHAR', 'NULL') THEN TRY_CAST(x AS JSON)->>'$' ELSE x END
         ) AS v,
         due_at, priority, last_verified_at, updated_at, last_activity_at, TRY_CAST(asks_me AS BOOLEAN) AS asks_me,
         CASE json_type(TRY_CAST(labels AS JSON)) WHEN 'ARRAY' THEN TRY_CAST(labels AS JSON)
              WHEN 'VARCHAR' THEN CASE WHEN json_type(TRY_CAST(TRY_CAST(labels AS JSON)->>'$' AS JSON)) = 'ARRAY'
                                       THEN TRY_CAST(TRY_CAST(labels AS JSON)->>'$' AS JSON) END END AS labels,
         CASE json_type(TRY_CAST(attrs AS JSON)) WHEN 'OBJECT' THEN TRY_CAST(attrs AS JSON)
              WHEN 'VARCHAR' THEN CASE WHEN json_type(TRY_CAST(TRY_CAST(attrs AS JSON)->>'$' AS JSON)) = 'OBJECT'
                                       THEN TRY_CAST(TRY_CAST(attrs AS JSON)->>'$' AS JSON) END END AS attrs
  FROM stage_items
)
SELECT rid, v[1] AS sweep_id, v[2] AS source, v[3] AS key, v[4] AS system, v[5] AS kind,
         v[6] AS url, v[7] AS title, v[8] AS summary_md, v[9] AS status, v[10] AS owner,
         v[11] AS waiting_on, due_at, priority, last_verified_at, v[12] AS evidence_line,
         v[13] AS thread, v[14] AS closes, labels, updated_at, last_activity_at, v[15] AS last_actor,
         left(v[16], 300) AS last_comment, asks_me, attrs
FROM n;

-- The stage as the merge and the guard read it. Text columns are read as plain text:
-- a value that arrived as a JSON string ('"abc"', e.g. inserted from a JSON source
-- without ->>) is unquoted and a JSON null becomes NULL, so keys join and statuses
-- match whatever wrote the stage. `rid` is the stage row, for deleting it.
-- lane: the lane_map lane of the pair, except that an item waiting on others that
-- the person owns needs them when it is their move (the rule of w.item_lanes).
-- updated_at, last_activity_at, last_actor: when the object last changed in its
-- source, when someone last acted on it, and who; ranking and stale detection read
-- them. `undated` marks a row without either time (the merge counts it per source).
-- last_comment, asks_me: one line on the last comment or message and whether it asks
-- something of the person; the curation reads them.
-- thread: the conversation the object belongs to; closes: the key of an object it
-- closes (an object that closes another one). The merge links by them (§1).
-- labels: a JSON list of strings; attrs: a JSON object of source facts, completed
-- with the keys the presets map from source fields (w.attr_map, §14.2). Either one may
-- arrive as a JSON string holding the list or object (a stager that quoted it); it
-- is read as what the string holds.
-- fingerprint: the one formula the merge compares links by (setup.md, version 3:
-- kind, status, owner, waiting_on and url, then each of the kind's fingerprint_attrs
-- and board_status that the row has, so a reworded title or summary is not a
-- change, a changed board status or a kind's tracked fact is); a stager never
-- computes it. problem: why the merge rejects the row (unknown source, or a
-- key without the source's key_prefix, default "<system>:"). A `manual:` key is the generic
-- class of items a person entered by hand before their source had keys; every source
-- may carry it (setup.md, "Keys").
CREATE OR REPLACE VIEW w.staged AS
WITH cfg AS (
  SELECT coalesce(from_json(max(value) FILTER (WHERE key = 'owners'), '["varchar"]'), []) AS owners,
         coalesce(from_json(max(value) FILTER (WHERE key = 'owner_statuses'), '["varchar"]'), []) AS owner_statuses,
         coalesce(max(value) FILTER (WHERE key = 'sources'), '[]') AS sources,
         coalesce(TRY_CAST(TRY_CAST(max(value) FILTER (WHERE key = 'curation') AS JSON)->>'request_reviewer_after_days' AS INTEGER), 2) AS chase_days
  FROM meta
),
src AS (
  SELECT CAST(s->>'id' AS VARCHAR) AS id,
         CAST(coalesce(s->>'key_prefix', (s->>'system') || ':') AS VARCHAR) AS prefix,
         CAST(s->'collect'->>'kind' AS VARCHAR) AS collect
  FROM (SELECT unnest(from_json(sources, '["json"]')) AS s FROM cfg)
),
r AS (
  SELECT rid, sweep_id, source, key, system, kind, url, title, summary_md, status, owner,
         waiting_on, due_at, priority, last_verified_at, evidence_line, thread, closes, labels,
         updated_at, last_activity_at, last_actor, last_comment, asks_me,
         CASE WHEN attrs IS NULL THEN NULL
              ELSE json_merge_patch(attrs, coalesce((
                SELECT json_group_object(m.attr, json_extract(attrs, '$."' || m.field || '"'))
                FROM attr_map m
                WHERE m.kind = stage_rows.kind AND json_extract(attrs, '$."' || m.field || '"') IS NOT NULL
                  AND json_extract(attrs, '$."' || m.attr || '"') IS NULL), '{}'))
         END AS attrs
  FROM stage_rows
)
SELECT r.*,
       l.lane AS mapped_lane,
       CASE WHEN l.lane = 'waiting' AND list_contains(cfg.owners, r.owner)
                 AND (list_contains(cfg.owners, r.waiting_on)
                      OR list_contains(cfg.owner_statuses, r.kind || '/' || r.status)
                      OR (coalesce(r.waiting_on, '') = '' AND len(list_filter(
                            range(0, least(greatest(date_diff('day', a.at, now()), 0), 60)),
                            x -> isodow(a.at + x * INTERVAL 1 DAY) < 6)) >= cfg.chase_days))
            THEN 'needs_you'
            -- An own item whose status could not be read for as long (unreadable).
            WHEN l.lane = 'watch' AND r.status = 'unknown' AND list_contains(cfg.owners, r.owner)
                 AND len(list_filter(range(0, least(greatest(date_diff('day', a.at, now()), 0), 60)),
                                     x -> isodow(a.at + x * INTERVAL 1 DAY) < 6)) >= cfg.chase_days
            THEN 'needs_you' ELSE l.lane END AS lane,
       r.updated_at IS NULL AND r.last_activity_at IS NULL AS undated,
       md5(concat_ws('|', r.kind, r.status, coalesce(r.owner, ''), coalesce(r.waiting_on, ''),
                     coalesce(r.url, ''))
           -- array_to_string of an empty list is NULL: no tracked attribute adds nothing.
           || coalesce(array_to_string(list_transform(
                list_filter(list_sort(list_distinct(list_concat(['board_status'], coalesce(d.fingerprint_attrs, [])))),
                            a -> json_extract_string(r.attrs, '$."' || a || '"') IS NOT NULL),
                a -> '|' || a || '=' || json_extract_string(r.attrs, '$."' || a || '"')), ''), '')) AS fingerprint,
       CASE WHEN src.id IS NULL THEN 'unknown source'
             WHEN r.key IS NULL OR NOT (starts_with(r.key, src.prefix) OR starts_with(r.key, 'manual:'))
               THEN 'key must start with ' || src.prefix
             -- A prefix keeps sources apart; a `manual:` key stays with the source that has it.
             WHEN starts_with(r.key, 'manual:')
                  AND (EXISTS (SELECT 1 FROM links k WHERE k.key = r.key AND k.source <> r.source)
                       OR EXISTS (SELECT 1 FROM stage_rows o WHERE o.sweep_id = r.sweep_id AND o.key = r.key
                                    AND o.source <> r.source))
               THEN 'key ' || r.key || ' belongs to another source'
       END AS problem,
       -- owner and waiting_on swapped (the guard's staged_owner_swapped): by the kind's
       -- person_is (w.kind_defs), the person owns what is a request of them, or someone
       -- else owns the person's own item while it waits on the person. Open rows of a
       -- skill source only: its collecting agent reads the kind's line and can fix the
       -- row, while a program's fixed transform (which may read a whole team's changes)
       -- would lose the source's whole read.
       src.collect = 'skill' AND len(cfg.owners) > 0 AND l.lane IS DISTINCT FROM 'done'
         AND CASE d.person_is
               WHEN 'waiting_on' THEN list_contains(cfg.owners, r.owner)
                                      AND coalesce(r.waiting_on, '') <> '' AND NOT list_contains(cfg.owners, r.waiting_on)
               WHEN 'owner' THEN coalesce(r.owner, '') <> '' AND NOT list_contains(cfg.owners, r.owner)
                                 AND list_contains(cfg.owners, r.waiting_on)
               ELSE false END AS owner_swapped
FROM r JOIN cfg ON true
-- The time the chase and unreadable rules count from: as in w.item_lanes, the first sighting when
-- the source gives no time.
JOIN LATERAL (SELECT coalesce(r.last_activity_at, r.updated_at,
                              (SELECT min(k.first_seen_at) FROM links k WHERE k.key = r.key), now()) AS at) a ON true
LEFT JOIN lane_map l ON l.kind = r.kind AND l.status = r.status
LEFT JOIN kind_defs d ON d.kind = r.kind
LEFT JOIN src ON src.id = r.source;

-- The pending sweep request (meta 'request') and what is wrong with it. The board's
-- actions write well-formed ones; one written by hand may not be. plan.sql runs only a
-- request without a problem; the open step logs and drops one with a problem, so it
-- never blocks quick sweeps. A seed never reopens a sweep that already merged.
CREATE OR REPLACE VIEW w.sweep_request AS
SELECT request, j,
       CASE WHEN j IS NULL OR json_type(j) <> 'OBJECT' THEN 'request_invalid'
            -- Each named field is a JSON string or null (->> would turn [] into the text '[]').
            WHEN coalesce(json_type(j, '$.mode'), 'NULL') NOT IN ('VARCHAR', 'NULL')
                 OR coalesce(json_type(j, '$.sweep_id'), 'NULL') NOT IN ('VARCHAR', 'NULL')
                 OR coalesce(json_type(j, '$.key'), 'NULL') NOT IN ('VARCHAR', 'NULL')
                 OR coalesce(json_type(j, '$.source'), 'NULL') NOT IN ('VARCHAR', 'NULL')
              THEN 'request_invalid'
            WHEN coalesce(j->>'mode', 'full') NOT IN ('full', 'seed', 'item') THEN 'request_invalid'
            WHEN (j->>'tries') IS NOT NULL AND coalesce(TRY_CAST(j->>'tries' AS INTEGER) < 0, true) THEN 'request_invalid'
            WHEN (j->>'mode') = 'seed' AND nullif(trim(coalesce(j->>'sweep_id', '')), '') IS NULL THEN 'request_invalid'
            -- A seed reads only its staged rows; without them it would take a quick sweep for nothing.
            WHEN (j->>'mode') = 'seed'
                 AND NOT EXISTS (SELECT 1 FROM w.staged t WHERE t.sweep_id = json_extract_string(j, '$.sweep_id'))
                 AND NOT EXISTS (SELECT 1 FROM sweeps s WHERE s.sweep_id = json_extract_string(j, '$.sweep_id') AND s.new IS NOT NULL)
              THEN 'request_invalid'
            WHEN (j->>'mode') = 'item' AND nullif(trim(coalesce(j->>'key', '')), '') IS NULL THEN 'request_invalid'
            -- A source the board does not have would select nothing, so it never runs.
            WHEN (j->>'source') IS NOT NULL AND NOT EXISTS (
                   SELECT 1 FROM (SELECT unnest(from_json(coalesce((SELECT max(value) FROM meta WHERE key = 'sources'), '[]'), '["json"]')) AS s)
                   WHERE CAST(s->>'id' AS VARCHAR) = json_extract_string(j, '$.source'))
              THEN 'request_invalid'
            WHEN (j->>'mode') = 'seed' AND EXISTS (SELECT 1 FROM sweeps s WHERE s.sweep_id = json_extract_string(j, '$.sweep_id') AND s.new IS NOT NULL)
              THEN 'request_sweep_merged'
       END AS problem
FROM (SELECT value AS request, TRY_CAST(value AS JSON) AS j FROM meta WHERE key = 'request');

-- Rows staged under a merged sweep before 0.2.12 refused them (guard
-- staged_sweep_merged) would stop every later write; no merge reads them again.
DELETE FROM w.stage_items WHERE (CASE WHEN json_type(TRY_CAST(sweep_id AS JSON)) = 'VARCHAR' THEN TRY_CAST(sweep_id AS JSON)->>'$' ELSE sweep_id END) IN (SELECT sweep_id FROM w.sweeps WHERE new IS NOT NULL);
DELETE FROM w.stage_status WHERE (CASE WHEN json_type(TRY_CAST(sweep_id AS JSON)) = 'VARCHAR' THEN TRY_CAST(sweep_id AS JSON)->>'$' ELSE sweep_id END) IN (SELECT sweep_id FROM w.sweeps WHERE new IS NOT NULL);
DELETE FROM w.stage_calendar WHERE (CASE WHEN json_type(TRY_CAST(sweep_id AS JSON)) = 'VARCHAR' THEN TRY_CAST(sweep_id AS JSON)->>'$' ELSE sweep_id END) IN (SELECT sweep_id FROM w.sweeps WHERE new IS NOT NULL)
