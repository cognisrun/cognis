-- The stage as the merge and the guard read it. Text columns are read as plain text:
-- a value that arrived as a JSON string ('"abc"', e.g. inserted from a JSON source
-- without ->>) is unquoted and a JSON null becomes NULL, so keys join and statuses
-- match whatever wrote the stage. `rid` is the stage row, for deleting it.
-- lane: the lane_map lane of the pair, except that an item waiting on others that
-- the person owns needs them when it is their move (the rule of w.item_lanes).
-- thread: the conversation the object belongs to; closes: the key of an object it
-- closes (a pull request closing an issue). The merge links by them (§1).
-- fingerprint: the one formula the merge compares links by (setup.md); a stager
-- never computes it. problem: why the merge rejects the row (unknown source, or a
-- key without the source's key_prefix, default "<system>:").
CREATE OR REPLACE VIEW w.staged AS
WITH cfg AS (
  SELECT coalesce(from_json(max(value) FILTER (WHERE key = 'owners'), '["varchar"]'), []) AS owners,
         coalesce(from_json(max(value) FILTER (WHERE key = 'owner_statuses'), '["varchar"]'), []) AS owner_statuses,
         coalesce(max(value) FILTER (WHERE key = 'sources'), '[]') AS sources
  FROM meta
),
src AS (
  SELECT CAST(s->>'id' AS VARCHAR) AS id,
         CAST(coalesce(s->>'key_prefix', (s->>'system') || ':') AS VARCHAR) AS prefix
  FROM (SELECT unnest(from_json(sources, '["json"]')) AS s FROM cfg)
),
n AS (
  SELECT rowid AS rid,
         list_transform(
           [sweep_id, source, key, system, kind, url, title, summary_md, status, owner, waiting_on, evidence_line, thread, closes],
           x -> CASE WHEN json_type(TRY_CAST(x AS JSON)) IN ('VARCHAR', 'NULL') THEN TRY_CAST(x AS JSON)->>'$' ELSE x END
         ) AS v,
         due_at, priority, last_verified_at
  FROM stage_items
),
r AS (
  SELECT rid, v[1] AS sweep_id, v[2] AS source, v[3] AS key, v[4] AS system, v[5] AS kind,
         v[6] AS url, v[7] AS title, v[8] AS summary_md, v[9] AS status, v[10] AS owner,
         v[11] AS waiting_on, due_at, priority, last_verified_at, v[12] AS evidence_line,
         v[13] AS thread, v[14] AS closes
  FROM n
)
SELECT r.*,
       l.lane AS mapped_lane,
       CASE WHEN l.lane = 'waiting' AND list_contains(cfg.owners, r.owner)
                 AND (coalesce(r.waiting_on, '') = '' OR list_contains(cfg.owners, r.waiting_on)
                      OR list_contains(cfg.owner_statuses, r.kind || '/' || r.status))
            THEN 'needs_you' ELSE l.lane END AS lane,
       md5(concat_ws('|', r.kind, r.status, r.title, coalesce(r.url, ''), coalesce(r.summary_md, ''),
                     coalesce(r.owner, ''), coalesce(r.waiting_on, ''),
                     coalesce(CAST(r.due_at AS VARCHAR), ''), coalesce(CAST(r.priority AS VARCHAR), ''))) AS fingerprint,
       CASE WHEN src.id IS NULL THEN 'unknown source'
            WHEN r.key IS NULL OR NOT starts_with(r.key, src.prefix) THEN 'key must start with ' || src.prefix
       END AS problem
FROM r JOIN cfg ON true
LEFT JOIN lane_map l ON l.kind = r.kind AND l.status = r.status
LEFT JOIN src ON src.id = r.source
