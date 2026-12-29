-- cognis_guard: data_sql evaluates this view after every batch that writes the
-- ledger and before it publishes; each row aborts the batch with its problem.
-- now() is the batch's transaction time. The sweep stamps swept_at = now() on
-- every item it writes and a person's action stamps person_at = now(), so rows
-- stamped with it are the rows this batch wrote. Column ownership follows
-- Journal's decided_digest: each writer's UPDATE stores the digest of the
-- columns it must not change, computed from the row before the update (SET
-- expressions read the old row); here it is recomputed from the new row. The
-- sweep (the setup agent) owns the collected columns, a person (document
-- actions run as user:<email>) owns the person columns. Without a row-level
-- change set it catches mistakes, not a hostile writer. Items are never
-- deleted: every key the log saw arrive must still exist.
CREATE OR REPLACE VIEW w.cognis_guard AS
WITH
actor AS (SELECT current_actor() AS id),
setting AS (SELECT max(value) FILTER (WHERE key = 'agent') AS agent FROM meta),
touched AS (
  SELECT *,
    md5(concat_ws('|', key, system, kind, coalesce(url, ''), title, coalesce(summary_md, ''), lane,
                  status, coalesce(owner, ''), coalesce(waiting_on, ''),
                  coalesce(CAST(due_at AS VARCHAR), ''), coalesce(CAST(priority AS VARCHAR), ''),
                  fingerprint, sweep_id, source, CAST(first_seen_at AS VARCHAR),
                  CAST(last_seen_at AS VARCHAR), coalesce(CAST(last_verified_at AS VARCHAR), ''),
                  CAST(swept_at AS VARCHAR), sweep_check)) AS collected_digest,
    md5(concat_ws('|', coalesce(person_state, ''), coalesce(person_fingerprint, ''),
                  coalesce(CAST(snoozed_until AS VARCHAR), ''), coalesce(journal_item_id, ''),
                  coalesce(CAST(person_at AS VARCHAR), ''))) AS person_digest
  FROM items WHERE swept_at = now() OR person_at = now()
)
SELECT 'item ' || t.key || ': unknown status ' || t.kind || '/' || t.status AS problem
FROM touched t LEFT JOIN status_lanes s ON s.kind = t.kind AND s.status = t.status
WHERE s.lane IS NULL
UNION ALL
SELECT 'item ' || t.key || ': lane ' || t.lane || ' does not match status ' || t.status
FROM touched t JOIN status_lanes s ON s.kind = t.kind AND s.status = t.status
WHERE s.lane <> t.lane
UNION ALL
SELECT 'item ' || key || ': person_state must be done, dropped or empty' FROM touched
WHERE person_state IS NOT NULL AND person_state NOT IN ('done', 'dropped')
UNION ALL
SELECT 'item ' || key || ': url must be https' FROM touched
WHERE url IS NOT NULL AND NOT starts_with(url, 'https://')
UNION ALL
SELECT 'item ' || key || ': title must be 1 to 300 characters, summary at most 500' FROM touched
WHERE NOT coalesce(length(trim(title)) BETWEEN 1 AND 300, false) OR length(summary_md) > 500
UNION ALL
SELECT 'item ' || t.key || ': only the setup agent writes collected columns'
FROM touched t JOIN actor a ON true JOIN setting s ON true
WHERE t.swept_at = now() AND a.id IS DISTINCT FROM s.agent
UNION ALL
SELECT 'item ' || key || ': the sweep must not change person columns' FROM touched
WHERE swept_at = now() AND sweep_check IS DISTINCT FROM person_digest
UNION ALL
SELECT 'item ' || t.key || ': only a person writes person columns'
FROM touched t JOIN actor a ON true
WHERE t.person_at = now() AND NOT starts_with(a.id, 'user:')
UNION ALL
SELECT 'item ' || key || ': a person action must not change collected columns' FROM touched
WHERE person_at = now() AND person_check IS DISTINCT FROM collected_digest
UNION ALL
SELECT 'items are never deleted: ' || l.key FROM (SELECT DISTINCT key FROM log WHERE kind = 'new') l
WHERE l.key NOT IN (SELECT key FROM items)
UNION ALL
SELECT 'evidence for unknown item ' || e.key FROM evidence e
WHERE e.key NOT IN (SELECT key FROM items)
UNION ALL
SELECT 'staged item ' || coalesce(st.key, '?') || ': unknown status ' || coalesce(st.kind, '?') || '/' || coalesce(st.status, '?')
FROM stage_items st LEFT JOIN status_lanes s ON s.kind = st.kind AND s.status = st.status
WHERE s.lane IS NULL
UNION ALL
SELECT 'staged item ' || coalesce(key, '?') || ': needs a key, a title of 1 to 300 characters, a summary of at most 500 and an https url'
FROM stage_items
WHERE key IS NULL OR length(key) > 512 OR NOT coalesce(length(trim(title)) BETWEEN 1 AND 300, false)
   OR length(summary_md) > 500 OR (url IS NOT NULL AND NOT starts_with(url, 'https://'))
UNION ALL
SELECT 'source ' || coalesce(c.src->>'id', '?') || ': only the board agent reads sources'
FROM (SELECT unnest(from_json(coalesce((SELECT value FROM meta WHERE key = 'sources'), '[]'), '["json"]')) AS src) c
WHERE (c.src->>'agent') IS DISTINCT FROM (SELECT value FROM meta WHERE key = 'agent')
UNION ALL
SELECT 'the status vocabulary is fixed'
WHERE (SELECT md5(string_agg(kind || '/' || status || '/' || lane || '/' || CAST(final AS VARCHAR), ','
                              ORDER BY kind, status)) FROM status_lanes)
      IS DISTINCT FROM '9dd8bafe5bd55a2987124954d8cd2282';
