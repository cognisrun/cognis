-- The person's notes on an item (docs/specs/work-board-v2.md §18). A note without a
-- link_key is private: it never leaves the board. One with a link_key is a comment the
-- person sent to that link's source; proposal_id is the approved action that posts it, so
-- its state is the action's. A note belongs to the item, not to its state: closing, moving
-- or reopening the item leaves it alone. No text of a note goes to the log.
CREATE TABLE IF NOT EXISTS w.notes (
  id TEXT PRIMARY KEY, item_id TEXT NOT NULL, text TEXT NOT NULL, author TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL, edited_at TIMESTAMPTZ, link_key TEXT, proposal_id TEXT
);

-- state: private, sending, sent, failed or unknown: its run ended without saying whether it
-- posted (claim.json, act.json), so it may be in the source. An action nobody approved yet (the second write
-- of Send was lost) counts as failed after a few minutes, so the person can send it again.
CREATE OR REPLACE VIEW w.note_states AS
SELECT n.*, a.result_ref AS ref, a.done_at AS sent_at,
       CASE WHEN n.link_key IS NULL THEN 'private'
            WHEN a.result = 'done' THEN 'sent'
            WHEN a.result IN ('pending', 'waiting') THEN 'sending'
            WHEN a.result IS NULL AND p.state = 'open' AND p.created_at > now() - INTERVAL 5 MINUTE THEN 'sending'
            WHEN a.result = 'failed' AND a.reason IN ('the agent did not record a result', 'its run stopped without a result; check the target before trying again') THEN 'unknown'
            ELSE 'failed' END AS state,
       CASE WHEN n.link_key IS NOT NULL AND a.result = 'failed' THEN a.reason END AS reason
FROM notes n
LEFT JOIN proposal_actions a ON a.proposal_id = n.proposal_id AND a.n = 1
LEFT JOIN proposals p ON p.id = n.proposal_id;

-- The sources by ID with the label the person knows.
CREATE OR REPLACE VIEW w.source_labels AS
SELECT x->>'id' AS source, coalesce(x->>'label', x->>'id') AS label
FROM (SELECT unnest(from_json(coalesce((SELECT value FROM meta WHERE key = 'sources'), '[]'), '["json"]')) AS x);

-- Where the person may comment on an item: its links whose source lists the verb
-- `comment` in its actions, unless authorize says never. The origin comes first.
CREATE OR REPLACE VIEW w.comment_targets AS
SELECT l.item_id, l.key AS link_key, l.source, coalesce(s.label, l.source) AS source_label, l.title,
       row_number() OVER (PARTITION BY l.item_id ORDER BY l.role <> 'origin', l.first_seen_at, l.key) AS n
FROM links l
JOIN source_verbs v ON v.source = l.source AND v.verb = 'comment'
  AND (json_array_length(v.kinds) = 0 OR list_contains(from_json(v.kinds, '["varchar"]'), l.kind))
JOIN action_policy p ON p.kind = 'source.action' AND p.target = 'source:' || l.source AND p.mode <> 'never'
LEFT JOIN source_labels s ON s.source = l.source
WHERE l.state NOT IN ('gone', 'expired');

-- An item's notes, also of the items the curation merged into it.
CREATE OR REPLACE VIEW w.item_notes AS
SELECT n.item_id AS shown_on, n.* FROM note_states n
UNION ALL
SELECT c.merge_into, n.* FROM note_states n JOIN curation c ON c.item_id = n.item_id
WHERE c.merge_into IS NOT NULL AND c.merge_into <> n.item_id;

-- One row per item with notes, for the lists: entries for the detail (an agent that works
-- on the item gets the private ones), search_text for the search.
CREATE OR REPLACE VIEW w.item_note_rows AS
SELECT n.shown_on AS item_id,
       to_json(list({'id': n.id, 'text': n.text, 'author': regexp_replace(n.author, '^user:', ''),
                     'at': strftime(timezone('UTC', n.created_at), '%Y-%m-%dT%H:%M:%SZ'),
                     'edited': n.edited_at IS NOT NULL, 'state': n.state, 'reason': n.reason,
                     'url': CASE WHEN regexp_full_match(n.ref, 'https://\S+') THEN n.ref END,
                     'source': coalesce(s.label, l.source)} ORDER BY n.created_at, n.id)) AS entries,
       string_agg(n.text, chr(10) ORDER BY n.created_at, n.id) AS search_text
FROM item_notes n
LEFT JOIN links l ON l.key = n.link_key
LEFT JOIN source_labels s ON s.source = l.source
GROUP BY n.shown_on;

-- The comments the board posted, to know them again when their source is read. number: the
-- comment's own number at the end of its link or ID, the same in either form. It says which
-- comment only together with the object it is on.
CREATE OR REPLACE VIEW w.posted AS
SELECT substr(a.target, 8) AS source, l.key AS link_key, l.url AS link_url, a.item_id,
       a.result_ref AS ref, regexp_extract(replace(a.result_ref, '.', ''), '([0-9]{6,})/?$', 1) AS number,
       a.claimed_at - INTERVAL 1 MINUTE AS since, a.done_at + INTERVAL 1 MINUTE AS until
FROM proposal_actions a JOIN links l ON l.key = json_extract_string(a.params, '$.keys[0]')
WHERE a.kind = 'source.action' AND json_extract_string(a.params, '$.verb') = 'comment'
  AND a.result = 'done' AND a.result_ref IS NOT NULL;

-- Staged rows that only tell the board its own comment back. itself: the row is the comment
-- (a source that lists comments as items); else it is the last comment of its object, by its
-- ref; without a ref, only when it was made while posting and by the person.
CREATE OR REPLACE VIEW w.stage_echoes AS
WITH s AS (
  SELECT r.rid, r.sweep_id, r.source, r.key, r.url, r.last_activity_at, r.last_actor,
         nullif(trim(i.last_comment_ref), '') AS last_ref,
         regexp_extract(replace(r.key, '.', ''), '([0-9]{6,})/?$', 1) AS key_number,
         regexp_extract(replace(i.last_comment_ref, '.', ''), '([0-9]{6,})/?$', 1) AS last_number,
         coalesce(from_json((SELECT value FROM meta WHERE key = 'owners'), '["varchar"]'), []) AS owners
  FROM stage_rows r JOIN stage_items i ON i.rowid = r.rid
),
m AS (
  SELECT s.*, s.key <> p.link_key AND s.key NOT IN (SELECT key FROM links)
              AND (s.key = p.ref OR coalesce(s.url = p.ref, false)
                   OR (p.number <> '' AND s.key_number = p.number
                       AND (starts_with(s.key, p.link_key) OR coalesce(starts_with(s.url, p.link_url), false)))) AS itself,
         s.key = p.link_key
           AND CASE WHEN s.last_ref IS NOT NULL THEN s.last_ref = p.ref OR (p.number <> '' AND s.last_number = p.number)
                    ELSE coalesce(s.last_activity_at BETWEEN p.since AND p.until AND list_contains(s.owners, s.last_actor), false) END AS last
  FROM s JOIN posted p ON p.source = s.source
)
SELECT rid, sweep_id, key, any_value(last_activity_at) AS echo_at, bool_or(itself) AS itself
FROM m WHERE itself OR last GROUP BY rid, sweep_id, key
