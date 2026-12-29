-- The person's private notes on an item (docs/specs/work-board-v2.md §18). A note belongs to
-- the item, not to its state: closing, moving or reopening the item leaves it alone. No text
-- of a note goes to the log.
CREATE TABLE IF NOT EXISTS w.notes (
  id TEXT PRIMARY KEY, item_id TEXT NOT NULL, text TEXT NOT NULL, author TEXT NOT NULL,
  created_at TIMESTAMPTZ NOT NULL, edited_at TIMESTAMPTZ
);

-- 0.2.34 and 0.2.35 could also send a note as a comment. Their notes stay as private ones,
-- whatever became of them, and what still waited to be sent is removed. Remove this, and what
-- cognis/models keeps for these releases, once no board is on them.
DELETE FROM w.log WHERE kind = 'authorized' AND key IN (SELECT 'action:' || a.proposal_id || ':' || a.n FROM w.proposal_actions a JOIN w.proposals p ON p.id = a.proposal_id WHERE p.origin = 'board' AND p.input_ref = 'note');
DELETE FROM w.proposal_actions WHERE proposal_id IN (SELECT id FROM w.proposals WHERE origin = 'board' AND input_ref = 'note');
DELETE FROM w.proposals WHERE origin = 'board' AND input_ref = 'note';
DROP VIEW IF EXISTS w.stage_echoes;
DROP VIEW IF EXISTS w.posted;
DROP VIEW IF EXISTS w.item_note_rows;
DROP VIEW IF EXISTS w.item_notes;
DROP VIEW IF EXISTS w.comment_targets;
DROP VIEW IF EXISTS w.source_labels;
DROP VIEW IF EXISTS w.note_states;
ALTER TABLE w.notes DROP COLUMN IF EXISTS link_key;
ALTER TABLE w.notes DROP COLUMN IF EXISTS proposal_id;
ALTER TABLE w.stage_items DROP COLUMN IF EXISTS last_comment_ref;

-- An item's notes, also of the items the curation merged into it.
CREATE OR REPLACE VIEW w.item_notes AS
SELECT n.item_id AS shown_on, n.* FROM notes n
UNION ALL
SELECT c.merge_into, n.* FROM notes n JOIN curation c ON c.item_id = n.item_id
WHERE c.merge_into IS NOT NULL AND c.merge_into <> n.item_id;

-- One row per item with notes, for the lists: entries for the detail and for an agent that
-- works on the item, search_text for the search.
CREATE OR REPLACE VIEW w.item_note_rows AS
SELECT shown_on AS item_id,
       to_json(list({'id': id, 'text': text, 'author': regexp_replace(author, '^user:', ''),
                     'at': strftime(timezone('UTC', created_at), '%Y-%m-%dT%H:%M:%SZ'),
                     'edited': edited_at IS NOT NULL} ORDER BY created_at, id)) AS entries,
       string_agg(text, chr(10) ORDER BY created_at, id) AS search_text
FROM item_notes GROUP BY shown_on
