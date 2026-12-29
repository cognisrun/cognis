-- cognis_guard: data_sql evaluates this view after every batch that writes the
-- ledger and before it publishes; each row aborts the batch with its problem.
-- now() is the batch's transaction time, so rows stamped with it are the rows this
-- batch wrote. Item writers (docs/specs/work-board-v2.md §1):
--   the sweep (the board agent) stamps swept_at = now() and owns the collected
--   columns; a person's action (document actions run as user:<email>) stamps
--   person_at = now() and owns the person columns; an applied proposal action
--   stamps only updated_at = now() and needs an authorized action done in the same
--   batch. Each writer's UPDATE stores the digest of the columns it must not change,
--   computed from the row before the update (SET expressions read the old row);
--   here it is recomputed from the new row. Without a row-level change set it
--   catches mistakes, not a hostile writer. Items and links are never deleted.
-- Proposal actions (§2–§4): the mode of a new action is the setup's (action_policy),
-- never the writer's choice; an action runs only once authorized, `approved` by a
-- person or `pre` under an `auto` rule, bound by a log row to what was authorized,
-- and a target's result comes from its agent. Every step that runs actions (apply,
-- claim) checks the policy again, so a mode column changed later grants nothing.
-- The guard sees current rows only: a writer that rewrites an old log row defeats
-- the binding; a message in the person's name still passes the draft gate.
CREATE OR REPLACE VIEW w.cognis_guard AS
WITH
actor AS (SELECT current_actor() AS id),
setting AS (
  SELECT max(value) FILTER (WHERE key = 'agent') AS agent,
         coalesce(from_json(max(value) FILTER (WHERE key = 'workers'), '["varchar"]'), []) AS workers,
         coalesce(max(value) FILTER (WHERE key = 'targets'), '[]') AS targets,
         coalesce(max(value) FILTER (WHERE key = 'authorize'), '[]') AS authorize
  FROM meta
),
target AS (
  SELECT CAST(t->>'id' AS VARCHAR) AS id, CAST(t->>'type' AS VARCHAR) AS type, CAST(t->>'agent' AS VARCHAR) AS agent
  FROM (SELECT unnest(from_json(targets, '["json"]')) AS t FROM setting)
),
touched AS (
  SELECT *,
    md5(concat_ws('|', id, title, kind, coalesce(owner, ''), coalesce(holder, ''), coalesce(holder_kind, ''),
                  coalesce(waiting_on, ''), lane, coalesce(CAST(priority AS VARCHAR), ''),
                  coalesce(CAST(due_at AS VARCHAR), ''), coalesce(last_said, ''), coalesce(last_said_by, ''),
                  coalesce(CAST(last_said_at AS VARCHAR), ''), CAST(first_seen_at AS VARCHAR), fingerprint,
                  coalesce(summary_md, ''), CAST(last_seen_at AS VARCHAR),
                  coalesce(CAST(last_verified_at AS VARCHAR), ''), sweep_id, CAST(swept_at AS VARCHAR),
                  sweep_check, coalesce(family, ''), coalesce(area, ''),
                  coalesce(CAST(labels AS VARCHAR), ''), coalesce(CAST(attrs AS VARCHAR), ''),
                  coalesce(severity, ''), coalesce(group_key, ''))) AS collected_digest,
    md5(concat_ws('|', coalesce(person_state, ''), coalesce(person_fingerprint, ''),
                  coalesce(CAST(snoozed_until AS VARCHAR), ''), coalesce(journal_item_id, ''),
                  coalesce(CAST(plan_day AS VARCHAR), ''), coalesce(CAST(plan_rank AS VARCHAR), ''),
                  coalesce(CAST(estimate_min AS VARCHAR), ''), coalesce(next_action, ''),
                  coalesce(CAST(owner_seen_at AS VARCHAR), ''), coalesce(CAST(person_at AS VARCHAR), ''))) AS person_digest
  FROM items WHERE swept_at = now() OR person_at = now() OR updated_at = now()
),
-- The derived views below parse the settings' JSON; DuckDB evaluates each one once for
-- all its uses. Do not add MATERIALIZED: in a view read back from the ledger file
-- (DuckDB 1.4.3) it doubles the time of planning the guard, so of every write.
g_vocab_presets AS (SELECT * FROM vocab_presets),
g_kind_defs AS (SELECT * FROM kind_defs),
g_lane_map AS (SELECT * FROM lane_map),
g_source_verbs AS (SELECT * FROM source_verbs),
g_action_policy AS (SELECT * FROM action_policy),
g_item_lanes AS (SELECT * FROM item_lanes),
g_staged AS (SELECT * FROM staged),
new_action AS (
  SELECT a.*, p.mode AS policy, p.reason AS policy_reason
  -- Actions are written with their proposal or in the batch that marks it
  -- interpreted (interpret.md); settle marks it otherwise, so its batch checks them.
  FROM proposal_actions a JOIN proposals r ON r.id = a.proposal_id
   AND (r.created_at = now() OR r.interpreted_at = now())
  LEFT JOIN g_action_policy p ON p.kind = a.kind AND p.target = a.target
)
-- Lanes follow the vocabulary (lane_map) and the setup's owners (item_lanes) when
-- the sweep writes an item; of a person's actions only Reopen (and its undo) moves one.
SELECT 'item_status_unknown' AS rule, 'item ' || t.id || ': unknown status of a link' AS problem
FROM touched t JOIN g_item_lanes l ON l.id = t.id
WHERE t.swept_at = now() AND l.lane IS NULL
UNION ALL
SELECT 'item_lane_mismatch' AS rule, 'item ' || t.id || ': lane ' || t.lane || ' does not match its links'
FROM touched t JOIN g_item_lanes l ON l.id = t.id
WHERE t.swept_at = now() AND l.lane <> t.lane
UNION ALL
SELECT 'item_lane_invalid' AS rule, 'item ' || id || ': lane must be needs_you, waiting, watch or done' FROM touched
WHERE lane NOT IN ('needs_you', 'waiting', 'watch', 'done')
UNION ALL
SELECT 'item_person_state_invalid' AS rule, 'item ' || id || ': person_state must be done, dropped or empty' FROM touched
WHERE person_state IS NOT NULL AND person_state NOT IN ('done', 'dropped')
UNION ALL
SELECT 'item_holder_kind_invalid' AS rule, 'item ' || id || ': holder_kind must be person, agent or other' FROM touched
WHERE holder_kind IS NOT NULL AND holder_kind NOT IN ('person', 'agent', 'other')
UNION ALL
SELECT 'item_text_length' AS rule, 'item ' || id || ': title must be 1 to 300 characters, summary at most 500' FROM touched
WHERE NOT coalesce(length(trim(title)) BETWEEN 1 AND 300, false) OR length(summary_md) > 500
UNION ALL
SELECT 'item_collected_by_setup_agent' AS rule, 'item ' || t.id || ': only the setup agent writes collected columns'
FROM touched t JOIN actor a ON true JOIN setting s ON true
WHERE (t.swept_at = now() OR t.updated_at = now()) AND a.id IS DISTINCT FROM s.agent
UNION ALL
SELECT 'item_sweep_changed_person_columns' AS rule, 'item ' || id || ': the sweep must not change person columns' FROM touched
WHERE swept_at = now() AND sweep_check IS DISTINCT FROM person_digest
  -- An item an applied action creates may be planned by another action of the batch.
  AND NOT EXISTS (SELECT 1 FROM proposal_actions a WHERE a.item_id = touched.id AND a.kind = 'item.create'
                  AND a.done_at = now() AND a.result = 'done')
UNION ALL
SELECT 'item_person_columns_by_person' AS rule, 'item ' || t.id || ': only a person writes person columns'
FROM touched t JOIN actor a ON true
WHERE t.person_at = now() AND NOT starts_with(a.id, 'user:')
UNION ALL
SELECT 'item_person_changed_collected_columns' AS rule, 'item ' || id || ': a person action must not change collected columns' FROM touched
WHERE person_at = now() AND person_check IS DISTINCT FROM collected_digest
UNION ALL
SELECT 'item_changed_unauthorized' AS rule, 'item ' || t.id || ': changed without an authorized action'
FROM touched t
WHERE t.updated_at = now() AND t.swept_at IS DISTINCT FROM now() AND t.person_at IS DISTINCT FROM now()
  AND NOT EXISTS (SELECT 1 FROM proposal_actions a WHERE a.item_id = t.id AND a.done_at = now()
                  AND a.result = 'done' AND a.authorized IN ('pre', 'approved'))
UNION ALL
SELECT 'item_deleted' AS rule, 'items are never deleted: ' || l.key FROM (SELECT DISTINCT key FROM log WHERE kind = 'new') l
WHERE l.key NOT IN (SELECT id FROM items)
UNION ALL
SELECT 'link_item_unknown' AS rule, 'link ' || key || ': unknown item ' || item_id FROM links WHERE item_id NOT IN (SELECT id FROM items)
UNION ALL
SELECT 'link_invalid' AS rule, 'link ' || key || ': needs an https url, a title of 1 to 300 characters and a known role' FROM links
WHERE last_seen_at = now() AND ((url IS NOT NULL AND NOT starts_with(url, 'https://'))
   OR NOT coalesce(length(trim(title)) BETWEEN 1 AND 300, false) OR length(summary_md) > 500
   OR role NOT IN ('origin', 'record', 'thread', 'message', 'signal', 'event', 'document', 'related'))
UNION ALL
SELECT 'link_deleted' AS rule, 'links are never deleted: ' || l.key FROM (SELECT DISTINCT key FROM log WHERE kind = 'linked') l
WHERE l.key NOT IN (SELECT key FROM links)
UNION ALL
-- A collected item's id is its origin link's key; only intake items (item:...) have none.
SELECT 'item_without_link' AS rule, 'links are never deleted: ' || i.id FROM items i
WHERE NOT starts_with(i.id, 'item:') AND i.id NOT IN (SELECT key FROM links)
UNION ALL
SELECT 'evidence_item_unknown' AS rule, 'evidence for unknown item ' || e.key FROM evidence e
WHERE e.key NOT IN (SELECT id FROM items)
UNION ALL
SELECT 'promise_invalid' AS rule, 'promise ' || id || ': needs a direction mine or theirs and a state open, kept, broken or dropped' FROM promises
WHERE direction NOT IN ('mine', 'theirs') OR state NOT IN ('open', 'kept', 'broken', 'dropped')
   OR (item_id IS NOT NULL AND item_id NOT IN (SELECT id FROM items))
UNION ALL
-- The board agent's curation (curate.md) judges only items that exist, with a verdict
-- and, for the person's move, a reason of the closed set (w.reasons), a why and a
-- next step; the curated step writes it, so only the board agent does.
SELECT 'curation_invalid' AS rule, 'curation of ' || c.item_id || ': needs a known item, a verdict actionable, watch, waiting, cleanup or noise, for actionable a known reason, a why and a next step of at most 200 characters, a priority urgent, high, normal or low, and a known item to merge into'
FROM curation c
WHERE c.item_id NOT IN (SELECT id FROM items)
   OR c.verdict NOT IN ('actionable', 'watch', 'waiting', 'cleanup', 'noise')
   OR (c.verdict = 'actionable' AND (c.reason IS NULL OR c.reason NOT IN (SELECT reason FROM reasons)
                                     OR NOT coalesce(length(trim(c.why)) BETWEEN 1 AND 200, false)
                                     OR NOT coalesce(length(trim(c.next_step)) BETWEEN 1 AND 200, false)))
   OR (c.verdict <> 'actionable' AND c.reason IS NOT NULL)
   OR length(c.why) > 200 OR length(c.next_step) > 200
   OR coalesce(c.priority NOT IN ('urgent', 'high', 'normal', 'low'), false)
   OR coalesce(c.top NOT BETWEEN 1 AND 5, false)
   OR coalesce(c.merge_into NOT IN (SELECT id FROM items), false)
UNION ALL
SELECT 'curation_by_setup_agent' AS rule, 'curation of ' || c.item_id || ': only the board agent curates'
FROM curation c JOIN actor a ON true JOIN setting s ON true
WHERE c.curated_at = now() AND a.id IS DISTINCT FROM s.agent
UNION ALL
-- The person's own priority: a person writes it, and no sweep or curation does.
SELECT 'prefs_invalid' AS rule, 'priority of ' || p.item_id || ': needs a known item, urgent, high, normal or low, and a place of top, next, more or watch'
FROM prefs p
WHERE p.item_id NOT IN (SELECT id FROM items)
   OR (p.priority IS NULL AND p.place IS NULL)
   OR coalesce(p.priority NOT IN ('urgent', 'high', 'normal', 'low'), false)
   OR coalesce(p.place NOT IN ('top', 'next', 'more', 'watch'), false)
   OR coalesce(p.place_prev NOT IN ('top', 'next', 'more', 'watch'), false)
UNION ALL
SELECT 'prefs_by_person' AS rule, 'priority of ' || p.item_id || ': only a person sets it'
FROM prefs p JOIN actor a ON true
WHERE p.set_at = now() AND NOT starts_with(a.id, 'user:')
UNION ALL
-- A Kanban move and the Updates seen mark: only a person makes them, onto a known
-- item and one of the board's columns.
SELECT 'move_invalid' AS rule, 'move of ' || m.item_id || ': needs a known item and a board column'
FROM board_moves m
WHERE m.set_at = now() AND (m.item_id NOT IN (SELECT id FROM items) OR m.board_column NOT IN (SELECT id FROM board_columns))
UNION ALL
SELECT 'move_by_person' AS rule, 'move of ' || m.item_id || ': only a person moves it'
FROM board_moves m JOIN actor a ON true
WHERE m.set_at = now() AND NOT starts_with(a.id, 'user:')
UNION ALL
-- A quick filter shows as a chip: a short name that is alone on its page, and only
-- facets the board has, since any other column would match nothing.
SELECT 'filter_invalid' AS rule, 'quick filter ' || f.name || ': needs a page of overview, board, areas, agents or sources, a name of at most 40 characters used once on that page, and a filter of facets, search and params that narrows something'
FROM filters f
WHERE f.updated_at = now() AND (
     f.page NOT IN ('overview', 'board', 'areas', 'agents', 'sources')
  OR length(trim(f.name)) NOT BETWEEN 1 AND 40
  OR json_type(f.filter) <> 'OBJECT' OR length(CAST(f.filter AS VARCHAR)) > 2048
  OR NOT list_has_all(['facets', 'search', 'params'], json_keys(f.filter))
  OR coalesce(json_type(f.filter, '$.facets') <> 'OBJECT', false)
  OR coalesce(json_type(f.filter, '$.params') <> 'OBJECT', false)
  OR coalesce(json_type(f.filter, '$.search') <> 'VARCHAR', false)
  OR len(coalesce(json_keys(f.filter, '$.facets'), [])) + len(coalesce(json_keys(f.filter, '$.params'), []))
     + length(trim(coalesce(f.filter->>'$.search', ''))) = 0
  -- What the page's own Filter panel offers.
  OR NOT list_has_all(CASE f.page
       WHEN 'overview' THEN ['f_area', 'f_source', 'f_kind', 'f_owner', 'waiting_label', 'f_state', 'priority_level', 'f_labels', 'f_fresh']
       WHEN 'board' THEN ['f_area', 'f_source', 'f_kind', 'f_owner', 'waiting_label', 'col', 'priority_level', 'f_labels', 'f_fresh']
       WHEN 'areas' THEN ['f_source', 'f_kind', 'f_owner', 'waiting_label', 'f_state', 'priority_level', 'f_labels', 'f_fresh']
       WHEN 'agents' THEN ['verb', 'agent', 'state', 'f_source', 'f_area']
       ELSE ['f_area', 'f_kind', 'f_owner', 'waiting_label', 'f_state', 'priority_level', 'f_labels', 'f_fresh'] END,
                      coalesce(json_keys(f.filter, '$.facets'), []))
  OR EXISTS (SELECT 1 FROM (SELECT unnest(coalesce(json_keys(f.filter, '$.facets'), [])) AS k) x
             WHERE json_type(f.filter, '$.facets.' || k) <> 'ARRAY' OR json_array_length(f.filter, '$.facets.' || k) = 0
               OR len(list_filter(coalesce(TRY_CAST(json_extract(f.filter, '$.facets.' || k) AS VARCHAR[]), []), v -> regexp_matches(coalesce(v, ''), '\S')))
                  <> json_array_length(f.filter, '$.facets.' || k))
  OR NOT list_has_all(CASE WHEN f.page = 'board' THEN ['board_view'] ELSE [] END, coalesce(json_keys(f.filter, '$.params'), []))
  OR EXISTS (SELECT 1 FROM filters o WHERE o.page = f.page AND o.id <> f.id AND lower(trim(o.name)) = lower(trim(f.name))))
UNION ALL
SELECT 'filter_limit' AS rule, 'page ' || page || ': at most 12 quick filters'
FROM filters GROUP BY page HAVING count(*) > 12
UNION ALL
SELECT 'mark_invalid' AS rule, 'mark ' || k.name || ': only a person sets updates_seen'
FROM marks k JOIN actor a ON true
WHERE k."at" = now() AND (k.name <> 'updates_seen' OR NOT starts_with(a.id, 'user:'))
UNION ALL
-- The stored focus pages read (refresh.json) has one state row. Its rows are derived
-- data: every refresh rebuilds them from the guarded tables, and recomputing them
-- here on every write would double the cost of each write.
SELECT 'focus_state_invalid' AS rule, 'the stored focus has ' || count(*) || ' state rows' FROM focus_state
HAVING count(*) > 1
UNION ALL
SELECT 'proposal_invalid' AS rule, 'proposal ' || id || ': unknown origin or state' FROM proposals
WHERE origin NOT IN ('quick_input', 'meeting', 'sweep', 'board') OR state NOT IN ('open', 'applied', 'dismissed')
UNION ALL
SELECT 'action_invalid' AS rule, 'proposal ' || a.proposal_id || ' action ' || a.n || ': unknown proposal, kind, group or title'
FROM proposal_actions a
WHERE a.proposal_id NOT IN (SELECT id FROM proposals)
   OR a.kind NOT IN (SELECT kind FROM g_action_policy)
   OR NOT coalesce(length(trim(a."group")) BETWEEN 1 AND 40, false)
   OR NOT coalesce(length(trim(a.title)) BETWEEN 1 AND 300, false)
   OR json_type(a.params) IS DISTINCT FROM 'OBJECT'
   OR coalesce(a.result NOT IN ('pending', 'done', 'failed', 'waiting'), false)
   OR coalesce(a.authorized NOT IN ('pre', 'approved'), false)
   OR a.mode NOT IN ('auto', 'ask')
UNION ALL
-- A source action runs only a verb its source offers, on objects collected from that
-- source (of the verb's kinds), checked when it is proposed and when it is authorized;
-- claim checks the verb again.
SELECT 'action_source_verb' AS rule, 'proposal ' || a.proposal_id || ' action ' || a.n || ': source ' || substr(a.target, 8)
       || ' does not offer ' || coalesce(json_extract_string(a.params, '$.verb'), '?') || ' on these objects'
FROM proposal_actions a
WHERE a.kind = 'source.action'
  AND ((a.proposal_id, a.n) IN (SELECT (proposal_id, n) FROM new_action) OR a.authorized_at = now())
  AND (NOT EXISTS (SELECT 1 FROM g_source_verbs v
                   WHERE 'source:' || v.source = a.target AND v.verb = json_extract_string(a.params, '$.verb'))
       OR coalesce(json_array_length(a.params->'keys'), 0) = 0
       OR EXISTS (SELECT 1 FROM (SELECT unnest(from_json(a.params->'keys', '["varchar"]')) AS key) k
                  WHERE NOT EXISTS (
                    SELECT 1 FROM links l, g_source_verbs v
                    WHERE l.key = k.key AND 'source:' || l.source = a.target
                      AND 'source:' || v.source = a.target AND v.verb = json_extract_string(a.params, '$.verb')
                      AND (json_array_length(v.kinds) = 0
                           OR list_contains(from_json(v.kinds, '["varchar"]'), l.kind)))))
UNION ALL
SELECT 'action_mode' AS rule, 'proposal ' || proposal_id || ' action ' || n || ': its mode is ' || coalesce(policy, 'never') || ' by the board setup'
FROM new_action
WHERE CASE WHEN coalesce(policy, 'never') = 'never'
           THEN mode <> 'ask' OR selected OR result IS DISTINCT FROM 'failed' OR reason IS NULL OR authorized IS NOT NULL
           ELSE mode <> policy OR result IS NOT NULL OR authorized IS NOT NULL END
UNION ALL
SELECT 'action_approval_by_person' AS rule, 'proposal ' || a.proposal_id || ' action ' || a.n || ': only a person approves an action'
FROM proposal_actions a JOIN actor u ON true
WHERE a.authorized_at = now() AND a.authorized = 'approved' AND NOT starts_with(u.id, 'user:')
UNION ALL
SELECT 'action_auto_rule' AS rule, 'proposal ' || a.proposal_id || ' action ' || a.n || ': runs without asking only under an auto rule of the board setup'
FROM proposal_actions a JOIN actor u ON true JOIN setting s ON true
LEFT JOIN g_action_policy p ON p.kind = a.kind AND p.target = a.target
WHERE a.authorized_at = now() AND a.authorized = 'pre'
  AND (u.id IS DISTINCT FROM s.agent OR p.mode IS DISTINCT FROM 'auto')
UNION ALL
SELECT 'action_not_allowed' AS rule, 'proposal ' || a.proposal_id || ' action ' || a.n || ': the board setup does not allow it'
FROM proposal_actions a LEFT JOIN g_action_policy p ON p.kind = a.kind AND p.target = a.target
WHERE a.authorized_at = now() AND coalesce(p.mode, 'never') = 'never'
UNION ALL
SELECT 'action_unauthorized' AS rule, 'proposal ' || proposal_id || ' action ' || n || ': runs only once authorized'
FROM proposal_actions WHERE result IN ('pending', 'done', 'waiting') AND authorized IS NULL
UNION ALL
-- An authorization binds to what was authorized: whoever authorizes writes a log row
-- (key action:<proposal>:<n>) with the digest of the action's kind, target, title
-- and params, as a person (approved) or the board agent (pre). An action changed
-- after that, or authorized without such a row, is refused in every later batch.
SELECT 'action_changed_after_authorization' AS rule, 'proposal ' || a.proposal_id || ' action ' || a.n || ': changed after it was authorized, or authorized by no one'
FROM proposal_actions a JOIN setting s ON true
WHERE a.authorized IS NOT NULL AND NOT EXISTS (
  SELECT 1 FROM log l
  WHERE l.kind = 'authorized' AND l.key = 'action:' || a.proposal_id || ':' || a.n
    AND l.text = a.authorized || ':' || md5(concat_ws('|', a.kind, a.target, a.title, CAST(a.params AS VARCHAR)))
    AND CASE a.authorized WHEN 'approved' THEN starts_with(l.actor, 'user:') ELSE l.actor = s.agent END)
UNION ALL
SELECT 'log_authorization_missing' AS rule, 'log: authorized action ' || l.key || ' no longer exists'
FROM log l WHERE l.kind = 'authorized'
  AND l.key NOT IN (SELECT 'action:' || proposal_id || ':' || n FROM proposal_actions)
UNION ALL
SELECT 'log_actor' AS rule, 'log: a row of this batch names another actor than ' || u.id
FROM log l JOIN actor u ON true WHERE l."at" = now() AND l.actor IS DISTINCT FROM u.id
UNION ALL
-- An item without a collected origin (item:<proposal>:<n>) exists only through its
-- applied item.create action.
SELECT 'item_created_without_action' AS rule, 'item ' || i.id || ': created without an applied item.create action'
FROM items i
WHERE starts_with(i.id, 'item:') AND NOT EXISTS (
  SELECT 1 FROM proposal_actions a
  WHERE a.item_id = i.id AND a.kind = 'item.create' AND a.result = 'done')
UNION ALL
SELECT 'action_result_by_target_agent' AS rule, 'proposal ' || a.proposal_id || ' action ' || a.n || ': only the agent of target ' || a.target || ' records its result'
FROM proposal_actions a JOIN actor u ON true JOIN setting s ON true LEFT JOIN target t ON t.id = a.target
WHERE a.done_at = now() AND a.result IN ('done', 'waiting')
  AND u.id IS DISTINCT FROM CASE WHEN a.target = 'board' OR starts_with(a.target, 'source:') THEN s.agent ELSE t.agent END
UNION ALL
-- Waits like the kind checks below: rows a sweep staged before a ledger upgrade are
-- read while the upgrade runs, before the settings write copies the presets in.
SELECT 'staged_status_unknown' AS rule, 'staged item ' || coalesce(key, '?') || ': unknown status ' || coalesce(kind, '?') || '/' || coalesce(status, '?')
FROM g_staged WHERE mapped_lane IS NULL
  AND NOT EXISTS (SELECT 1 FROM g_vocab_presets WHERE preset IS NULL)
UNION ALL
SELECT 'staged_item_invalid' AS rule, 'staged item ' || coalesce(key, '?') || ': needs a key, a title of 1 to 300 characters, a summary of at most 500 and an https url'
FROM g_staged
WHERE key IS NULL OR length(key) > 512 OR NOT coalesce(length(trim(title)) BETWEEN 1 AND 300, false)
   OR length(summary_md) > 500 OR (url IS NOT NULL AND NOT starts_with(url, 'https://'))
UNION ALL
SELECT 'staged_key_or_source' AS rule, 'staged item ' || coalesce(key, '?') || ' of source ' || coalesce(source, '?') || ': ' || problem
FROM g_staged WHERE problem IS NOT NULL
UNION ALL
-- On the person's own item they are the owner; on a request of them they are waiting_on.
SELECT 'staged_owner_swapped' AS rule, 'staged item ' || key || ': owner and waiting_on are swapped; for ' || kind
       || CASE WHEN (SELECT person_is FROM g_kind_defs d WHERE d.kind = s.kind) = 'owner'
               THEN ' the person is the owner (its author) and waiting_on whoever acts next'
               ELSE ' the owner is whoever asked (the author) and waiting_on the person' END
FROM g_staged s WHERE owner_swapped
UNION ALL
-- A merged sweep is history: its merge removed its stage, and nothing stages under its
-- id again (a seed under a merged id would reopen it and overwrite what it recorded).
SELECT 'staged_sweep_merged' AS rule, 'sweep ' || s.sweep_id || ' already merged: stage rows under a new sweep id'
-- The id as the merge reads it (w.staged): a JSON string is unquoted.
FROM (SELECT DISTINCT CASE WHEN json_type(TRY_CAST(sweep_id AS JSON)) = 'VARCHAR' THEN TRY_CAST(sweep_id AS JSON)->>'$' ELSE sweep_id END AS sweep_id
      FROM (SELECT sweep_id FROM stage_items UNION ALL SELECT sweep_id FROM stage_status
            UNION ALL SELECT sweep_id FROM stage_calendar)) t
JOIN sweeps s ON s.sweep_id = t.sweep_id
WHERE s.new IS NOT NULL
UNION ALL
SELECT 'staged_event_invalid' AS rule, 'staged event ' || coalesce(id, '?') || ': needs an id, a start, a title of 1 to 300 characters and an https url'
FROM stage_calendar
WHERE id IS NULL OR starts_at IS NULL OR NOT coalesce(length(trim(title)) BETWEEN 1 AND 300, false)
   OR (url IS NOT NULL AND NOT starts_with(url, 'https://'))
UNION ALL
SELECT 'staged_cursor_invalid' AS rule, 'cursor of source ' || coalesce(source, '?') || ': one per source and sweep, 1 to 1000 characters'
FROM (SELECT sweep_id, source, count(*) OVER (PARTITION BY sweep_id, source) AS n, cursor FROM stage_cursors)
WHERE n > 1 OR NOT coalesce(length(trim(cursor)) BETWEEN 1 AND 1000, false)
UNION ALL
SELECT 'source_transform' AS rule, 'source ' || coalesce(c.src->>'id', '?') || ': a transform is one SELECT over result.data'
FROM (SELECT unnest(from_json(coalesce((SELECT value FROM meta WHERE key = 'sources'), '[]'), '["json"]')) AS src) c
WHERE (c.src->'collect'->>'transform') IS NOT NULL
  AND ((c.src->'collect'->>'kind') IS DISTINCT FROM 'program'
       OR NOT regexp_matches(c.src->'collect'->>'transform', '^\s*(select|with)\s', 'i')
       OR contains(c.src->'collect'->>'transform', ';'))
UNION ALL
SELECT 'source_args' AS rule, 'source ' || coalesce(c.src->>'id', '?') || ': args are fixed arguments of a program tool, an object'
FROM (SELECT unnest(from_json(coalesce((SELECT value FROM meta WHERE key = 'sources'), '[]'), '["json"]')) AS src) c
WHERE (c.src->'collect'->'args') IS NOT NULL
  AND ((c.src->'collect'->>'kind') IS DISTINCT FROM 'program' OR json_type(c.src->'collect'->'args') <> 'OBJECT')
UNION ALL
-- Each key belongs to one source: no prefix may start another source's prefix.
SELECT 'source_key_prefix_overlap' AS rule, 'sources ' || a.id || ' and ' || b.id || ': key prefixes ' || a.prefix || ' and ' || b.prefix || ' overlap; give each source its own key_prefix'
FROM (SELECT s->>'id' AS id, coalesce(s->>'key_prefix', (s->>'system') || ':') AS prefix
      FROM (SELECT unnest(from_json(coalesce((SELECT value FROM meta WHERE key = 'sources'), '[]'), '["json"]')) AS s)) a
JOIN (SELECT s->>'id' AS id, coalesce(s->>'key_prefix', (s->>'system') || ':') AS prefix
      FROM (SELECT unnest(from_json(coalesce((SELECT value FROM meta WHERE key = 'sources'), '[]'), '["json"]')) AS s)) b
  ON a.id < b.id AND (starts_with(a.prefix, b.prefix) OR starts_with(b.prefix, a.prefix))
UNION ALL
SELECT 'lanes_invalid' AS rule, 'lanes: ' || coalesce(l->>'kind', '?') || '/' || coalesce(l->>'status', '?') || ' needs a kind, a status and a lane of needs_you, waiting, watch or done'
FROM (SELECT unnest(from_json(coalesce((SELECT value FROM meta WHERE key = 'lanes'), '[]'), '["json"]')) AS l)
WHERE coalesce(length(l->>'kind'), 0) = 0 OR coalesce(length(l->>'status'), 0) = 0
   OR coalesce(l->>'lane' NOT IN ('needs_you', 'waiting', 'watch', 'done'), true)
UNION ALL
-- Collectors use `unknown` when evidence is missing: it must never close an item,
-- whether the setup's lanes, its kinds or a preset maps it.
SELECT 'lanes_unknown_done' AS rule, 'lanes: ' || kind || '/unknown must stay on the board, not in lane done'
FROM g_lane_map WHERE status = 'unknown' AND lane = 'done'
UNION ALL
SELECT 'source_agent' AS rule, 'source ' || coalesce(c.src->>'id', '?') || ': only the board agent reads sources'
FROM (SELECT unnest(from_json(coalesce((SELECT value FROM meta WHERE key = 'sources'), '[]'), '["json"]')) AS src) c
WHERE (c.src->>'agent') IS DISTINCT FROM (SELECT value FROM meta WHERE key = 'agent')
UNION ALL
SELECT 'target_agent' AS rule, 'target ' || coalesce(t.id, '?') || ': its agent must be the board agent or one of the agents that may start work'
FROM target t JOIN setting s ON true
WHERE t.agent IS DISTINCT FROM s.agent AND NOT list_contains(s.workers, t.agent)
UNION ALL
SELECT 'target_invalid' AS rule, 'target ' || coalesce(id, '?') || ': needs its own ID other than board and a type of records, notes, chat or mail (a journal target needs a Journal grant the board cannot check yet)'
FROM target
-- `tickets` (0.2.0) only exists between a ledger upgrade and the settings write of
-- the same apply; the config schema no longer accepts it.
WHERE id IS NULL OR id = 'board' OR type NOT IN ('records', 'notes', 'chat', 'mail', 'tickets')
   OR (SELECT count(*) FROM target o WHERE o.id = target.id) > 1
UNION ALL
SELECT 'authorize_invalid' AS rule, 'authorize: ' || coalesce(r->>'kind', '?') || ' needs a known kind, a known target and a mode of auto, ask or never'
FROM (SELECT unnest(from_json(authorize, '["json"]')) AS r FROM setting)
-- ticket.* rules (0.2.0) only exist between a ledger upgrade and the settings write;
-- they match no action, so they grant nothing.
WHERE (CAST(r->>'kind' AS VARCHAR) NOT IN (SELECT kind FROM g_action_policy)
       AND NOT starts_with(CAST(r->>'kind' AS VARCHAR), 'ticket.'))
   OR coalesce(CAST(r->>'mode' AS VARCHAR) NOT IN ('auto', 'ask', 'never'), true)
   OR ((r->>'target') IS NOT NULL AND CAST(r->>'target' AS VARCHAR) NOT IN (SELECT target FROM g_action_policy))
UNION ALL
-- The vocabulary comes from the presets and the setup (lanes.sql): a source collects
-- only kinds it knows (`calendar` names a calendar source's events), and each kind
-- belongs to one family. Both wait while a named preset's content is not in meta yet:
-- a ledger upgrade runs before the settings write that copies the preset files in,
-- and that write is checked again with the full vocabulary.
SELECT 'source_kind_unknown' AS rule, 'source ' || coalesce(CAST(c.src->>'id' AS VARCHAR), '?') || ': unknown kind ' || k.kind
       || ' (known: ' || coalesce((SELECT string_agg(kind, ', ' ORDER BY kind) FROM g_kind_defs), 'none') || ')'
FROM (SELECT unnest(from_json(coalesce((SELECT value FROM meta WHERE key = 'sources'), '[]'), '["json"]')) AS src) c,
     LATERAL (SELECT CAST(unnest(from_json(coalesce(c.src->'kinds', '[]'), '["varchar"]')) AS VARCHAR) AS kind) k
WHERE k.kind <> 'calendar' AND k.kind NOT IN (SELECT kind FROM g_kind_defs)
  AND NOT EXISTS (SELECT 1 FROM g_vocab_presets WHERE preset IS NULL)
UNION ALL
SELECT 'kind_family' AS rule, 'kind ' || kind || ': needs a family of task, request, commitment, thread, meeting, signal or document'
FROM (SELECT kind FROM g_kind_defs UNION SELECT kind FROM g_lane_map) k
WHERE coalesce((SELECT family FROM g_kind_defs d WHERE d.kind = k.kind)
               NOT IN ('task', 'request', 'commitment', 'thread', 'meeting', 'signal', 'document', 'update'), true)
  AND NOT EXISTS (SELECT 1 FROM g_vocab_presets WHERE preset IS NULL)
UNION ALL
SELECT 'preset_unknown' AS rule, 'presets: ' || id || ' is not a preset of this board'
FROM g_vocab_presets WHERE preset IS NULL AND id NOT IN ('engineering', 'general')
UNION ALL
-- The package config schema has no maxItems; these limits are enforced here.
SELECT 'preset_limits' AS rule, 'presets: at most 3, each named once; own kinds: at most 24'
WHERE coalesce(json_array_length(TRY_CAST((SELECT value FROM meta WHERE key = 'presets') AS JSON)), 0) > 3
   OR (SELECT count(*) - count(DISTINCT p) FROM (SELECT unnest(from_json(coalesce(
         TRY_CAST((SELECT value FROM meta WHERE key = 'presets') AS JSON), '[]'), '["varchar"]')) AS p)) > 0
   OR coalesce(json_array_length(TRY_CAST((SELECT value FROM meta WHERE key = 'kinds') AS JSON)), 0) > 24
UNION ALL
SELECT 'areas_invalid' AS rule, 'areas: at most 6 of your own, each with its own ID other than other, a match that is not empty, at most 3 sort keys and 2 group keys'
FROM (
  -- One read of area_defs: the guard runs with every ledger write.
  SELECT count(*) AS areas,
         count(*) FILTER (WHERE id IS NULL OR id = 'other' OR NOT regexp_full_match(id, '[a-z][a-z0-9_]{0,31}')
                            -- a match whose every list is empty matches everything
                            OR json_type(match) IS DISTINCT FROM 'OBJECT'
                            OR regexp_full_match(CAST(match AS VARCHAR), '\{(\s*"[^"]*"\s*:\s*\[\s*\]\s*,?)*\s*\}')
                            OR json_array_length(sort) > 3 OR len(group_by) > 2) AS bad,
         count(*) - count(DISTINCT id) AS repeated
  FROM area_defs
) a
WHERE coalesce(json_array_length(TRY_CAST(nullif((SELECT value FROM meta WHERE key = 'areas'), 'null') AS JSON)), 0) > 6
   OR a.areas > 7 OR a.bad > 0 OR a.repeated > 0
UNION ALL
-- The recap (§17): facts name who did them, an agent records only its own acts, and
-- only the person edits a written line.
SELECT 'act_invalid' AS rule, 'act ' || key || ': who is me, unknown or an agent with its name'
FROM acts WHERE recorded_at = now() AND (who NOT IN ('me', 'agent', 'unknown') OR (who = 'agent') <> (coalesce(agent, '') <> ''))
UNION ALL
SELECT 'act_private' AS rule, 'staged act of ' || coalesce(source_label, 'an unknown source') || ': name a source that reports activity, and leave out one-to-one chats, chats of two or fewer or an unknown number of people, and private events (count them in rows_read). What was in a channel names it in space, exactly as in activity_spaces; members is only for chats, and members and space are NULL for mail, documents and events'
FROM act_stage_checked WHERE staged_at = now() AND refused
UNION ALL
SELECT 'act_read_invalid' AS rule, 'act_stage_reads: name a source that reports activity, part all or one of its activity_parts, and no reason but latest_only, no_access, too_many or failed'
FROM act_stage_reads r LEFT JOIN activity_sources s ON s.source = r.source
WHERE r.staged_at = now()
  AND (s.source IS NULL OR (coalesce(r.part, 'all') <> 'all' AND NOT list_contains(s.parts, r.part))
       OR r.reason NOT IN ('latest_only', 'no_access', 'too_many', 'failed'))
UNION ALL
SELECT 'agent_act' AS rule, 'agent_acts: ' || a.id || ' records only its own acts (agent), with an object or url and a verb finished, reviewed, decided, replied or progressed'
FROM agent_acts g, actor a
WHERE g.recorded_at = now() AND (g.agent <> a.id OR coalesce(g.object, g.url) IS NULL OR g.verb NOT IN ('finished', 'reviewed', 'decided', 'replied', 'progressed'))
UNION ALL
SELECT 'agent_act_private' AS rule, 'agent_acts: name the board source, give members for a chat or the space of a channel as the setup names it, and never record a chat of two or fewer people'
FROM agent_acts_refused WHERE recorded_at = now()
UNION ALL
SELECT 'recap_evidence' AS rule, 'recap_stage: ' || r.period_name || ' line ' || coalesce(CAST(r.n AS VARCHAR), '?') || ' cites a key that is not in recap_facts or recap_items'
FROM (SELECT *, CASE WHEN period IN ('day', 'week', 'month') THEN period ELSE 'unknown period' END AS period_name FROM recap_stage) r
WHERE r.staged_at = now()
  AND (NOT EXISTS (SELECT 1 FROM recap_seen o WHERE o.sweep_id = r.sweep_id) OR coalesce(json_type(r.evidence), '') <> 'ARRAY' OR json_array_length(r.evidence) = 0
       OR EXISTS (SELECT 1 FROM (SELECT unnest(CASE WHEN json_type(r.evidence) = 'ARRAY' THEN json_extract_string(r.evidence, '$[*]') ELSE [] END) AS key) e
                  WHERE e.key IS NULL OR (e.key NOT IN (SELECT key FROM acts) AND r.sweep_id || ' ' || e.key NOT IN (
                    SELECT i.sweep_id || ' item:' || i.item_id FROM recap_seen_items i JOIN recap_allowed k ON k.item_id = i.item_id))))
UNION ALL
-- Notes (§18): only the person writes theirs, and no agent carries a private one off the
-- board in an action. A comment is posted only on the person's own approval, with its text
-- on one object, and its result names what was posted, so the board knows it again.
SELECT 'note_invalid' AS rule, 'note ' || n.id || ': needs a known item, 1 to 2048 characters and, for a comment, a link of the board'
FROM notes n
WHERE (n.created_at = now() OR n.edited_at = now())
  AND (n.item_id NOT IN (SELECT id FROM items) OR NOT coalesce(length(trim(n.text)) BETWEEN 1 AND 2048, false)
       OR (n.link_key IS NOT NULL AND n.link_key NOT IN (SELECT key FROM links)) OR (n.link_key IS NULL) <> (n.proposal_id IS NULL))
UNION ALL
SELECT 'note_by_person' AS rule, 'note ' || n.id || ': only the person who writes it adds or edits it'
FROM notes n, actor a
WHERE (n.created_at = now() OR n.edited_at = now()) AND (NOT starts_with(a.id, 'user:') OR n.author <> a.id)
UNION ALL
SELECT 'note_copied' AS rule, 'proposal ' || a.proposal_id || ' action ' || a.n || ': holds a private note of the person, which never leaves the board; write it without the note'
FROM new_action a JOIN actor u ON NOT starts_with(u.id, 'user:')
-- A short note ("ok") counts only as a whole value: its words are in every text.
WHERE EXISTS (SELECT 1 FROM notes n WHERE n.link_key IS NULL
              AND contains(lower(CAST(to_json(a.title) AS VARCHAR) || ' ' || CAST(a.params AS VARCHAR)),
                           lower(CASE WHEN length(trim(n.text)) >= 12 THEN substr(CAST(to_json(trim(n.text)) AS VARCHAR), 2, length(CAST(to_json(trim(n.text)) AS VARCHAR)) - 2) ELSE CAST(to_json(trim(n.text)) AS VARCHAR) END)))
UNION ALL
SELECT 'comment_invalid' AS rule, 'proposal ' || a.proposal_id || ' action ' || a.n || ': a comment needs params.text and exactly one key'
FROM new_action a
WHERE a.kind = 'source.action' AND json_extract_string(a.params, '$.verb') = 'comment'
  AND (json_array_length(a.params->'keys') IS DISTINCT FROM 1 OR coalesce(trim(json_extract_string(a.params, '$.params.text')), '') = '')
UNION ALL
SELECT 'comment_by_person' AS rule, 'proposal ' || a.proposal_id || ' action ' || a.n || ': only the person sends a comment, from the item'
FROM (SELECT proposal_id, n, kind, params, authorized FROM new_action
      UNION ALL SELECT proposal_id, n, kind, params, authorized FROM proposal_actions WHERE authorized_at = now()) a JOIN actor u ON true
WHERE a.kind = 'source.action' AND json_extract_string(a.params, '$.verb') = 'comment'
  AND (a.authorized = 'pre' OR NOT EXISTS (
    SELECT 1 FROM notes n WHERE n.proposal_id = a.proposal_id AND n.author = u.id AND n.link_key = json_extract_string(a.params, '$.keys[0]')
      AND n.text = json_extract_string(a.params, '$.params.text')))
UNION ALL
SELECT 'comment_ref' AS rule, 'proposal ' || a.proposal_id || ' action ' || a.n || ': give the link or ID of the posted comment in result_ref'
FROM proposal_actions a
WHERE a.done_at = now() AND a.result = 'done' AND a.kind = 'source.action'
  AND json_extract_string(a.params, '$.verb') = 'comment' AND coalesce(trim(a.result_ref), '') = ''
UNION ALL
SELECT 'recap_edit' AS rule, 'recap ' || l.period || ' ' || l.starts_on || ': only the person edits a recap'
FROM recap_lines l, actor a WHERE l.person_at = now() AND NOT starts_with(a.id, 'user:');
