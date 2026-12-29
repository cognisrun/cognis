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
                  sweep_check)) AS collected_digest,
    md5(concat_ws('|', coalesce(person_state, ''), coalesce(person_fingerprint, ''),
                  coalesce(CAST(snoozed_until AS VARCHAR), ''), coalesce(journal_item_id, ''),
                  coalesce(CAST(plan_day AS VARCHAR), ''), coalesce(CAST(plan_rank AS VARCHAR), ''),
                  coalesce(CAST(estimate_min AS VARCHAR), ''), coalesce(next_action, ''),
                  coalesce(CAST(owner_seen_at AS VARCHAR), ''), coalesce(CAST(person_at AS VARCHAR), ''))) AS person_digest
  FROM items WHERE swept_at = now() OR person_at = now() OR updated_at = now()
),
new_action AS (
  SELECT a.*, p.mode AS policy, p.reason AS policy_reason
  -- Actions are written with their proposal or in the batch that marks it
  -- interpreted (interpret.md); settle marks it otherwise, so its batch checks them.
  FROM proposal_actions a JOIN proposals r ON r.id = a.proposal_id
   AND (r.created_at = now() OR r.interpreted_at = now())
  LEFT JOIN action_policy p ON p.kind = a.kind AND p.target = a.target
)
-- Lanes follow the vocabulary (lane_map) and the setup's owners (item_lanes) when
-- the sweep writes an item; a person's action never moves one.
SELECT 'item ' || t.id || ': unknown status of a link' AS problem
FROM touched t JOIN item_lanes l ON l.id = t.id
WHERE t.swept_at = now() AND l.lane IS NULL
UNION ALL
SELECT 'item ' || t.id || ': lane ' || t.lane || ' does not match its links'
FROM touched t JOIN item_lanes l ON l.id = t.id
WHERE t.swept_at = now() AND l.lane <> t.lane
UNION ALL
SELECT 'item ' || id || ': lane must be needs_you, waiting, watch or done' FROM touched
WHERE lane NOT IN ('needs_you', 'waiting', 'watch', 'done')
UNION ALL
SELECT 'item ' || id || ': person_state must be done, dropped or empty' FROM touched
WHERE person_state IS NOT NULL AND person_state NOT IN ('done', 'dropped')
UNION ALL
SELECT 'item ' || id || ': holder_kind must be person, agent or other' FROM touched
WHERE holder_kind IS NOT NULL AND holder_kind NOT IN ('person', 'agent', 'other')
UNION ALL
SELECT 'item ' || id || ': title must be 1 to 300 characters, summary at most 500' FROM touched
WHERE NOT coalesce(length(trim(title)) BETWEEN 1 AND 300, false) OR length(summary_md) > 500
UNION ALL
SELECT 'item ' || t.id || ': only the setup agent writes collected columns'
FROM touched t JOIN actor a ON true JOIN setting s ON true
WHERE (t.swept_at = now() OR t.updated_at = now()) AND a.id IS DISTINCT FROM s.agent
UNION ALL
SELECT 'item ' || id || ': the sweep must not change person columns' FROM touched
WHERE swept_at = now() AND sweep_check IS DISTINCT FROM person_digest
  -- An item an applied action creates may be planned by another action of the batch.
  AND NOT EXISTS (SELECT 1 FROM proposal_actions a WHERE a.item_id = touched.id AND a.kind = 'item.create'
                  AND a.done_at = now() AND a.result = 'done')
UNION ALL
SELECT 'item ' || t.id || ': only a person writes person columns'
FROM touched t JOIN actor a ON true
WHERE t.person_at = now() AND NOT starts_with(a.id, 'user:')
UNION ALL
SELECT 'item ' || id || ': a person action must not change collected columns' FROM touched
WHERE person_at = now() AND person_check IS DISTINCT FROM collected_digest
UNION ALL
SELECT 'item ' || t.id || ': changed without an authorized action'
FROM touched t
WHERE t.updated_at = now() AND t.swept_at IS DISTINCT FROM now() AND t.person_at IS DISTINCT FROM now()
  AND NOT EXISTS (SELECT 1 FROM proposal_actions a WHERE a.item_id = t.id AND a.done_at = now()
                  AND a.result = 'done' AND a.authorized IN ('pre', 'approved'))
UNION ALL
SELECT 'items are never deleted: ' || l.key FROM (SELECT DISTINCT key FROM log WHERE kind = 'new') l
WHERE l.key NOT IN (SELECT id FROM items)
UNION ALL
SELECT 'link ' || key || ': unknown item ' || item_id FROM links WHERE item_id NOT IN (SELECT id FROM items)
UNION ALL
SELECT 'link ' || key || ': needs an https url, a title of 1 to 300 characters and a known role' FROM links
WHERE last_seen_at = now() AND ((url IS NOT NULL AND NOT starts_with(url, 'https://'))
   OR NOT coalesce(length(trim(title)) BETWEEN 1 AND 300, false) OR length(summary_md) > 500
   OR role NOT IN ('origin', 'ticket', 'pr', 'thread', 'mail', 'alert', 'event', 'deploy'))
UNION ALL
SELECT 'links are never deleted: ' || l.key FROM (SELECT DISTINCT key FROM log WHERE kind = 'linked') l
WHERE l.key NOT IN (SELECT key FROM links)
UNION ALL
-- A collected item's id is its origin link's key; only intake items (item:...) have none.
SELECT 'links are never deleted: ' || i.id FROM items i
WHERE NOT starts_with(i.id, 'item:') AND i.id NOT IN (SELECT key FROM links)
UNION ALL
SELECT 'evidence for unknown item ' || e.key FROM evidence e
WHERE e.key NOT IN (SELECT id FROM items)
UNION ALL
SELECT 'promise ' || id || ': needs a direction mine or theirs and a state open, kept, broken or dropped' FROM promises
WHERE direction NOT IN ('mine', 'theirs') OR state NOT IN ('open', 'kept', 'broken', 'dropped')
   OR (item_id IS NOT NULL AND item_id NOT IN (SELECT id FROM items))
UNION ALL
SELECT 'proposal ' || id || ': unknown origin or state' FROM proposals
WHERE origin NOT IN ('quick_input', 'meeting', 'sweep') OR state NOT IN ('open', 'applied', 'dismissed')
UNION ALL
SELECT 'proposal ' || a.proposal_id || ' action ' || a.n || ': unknown proposal, kind, group or title'
FROM proposal_actions a
WHERE a.proposal_id NOT IN (SELECT id FROM proposals)
   OR a.kind NOT IN (SELECT kind FROM action_policy)
   OR NOT coalesce(length(trim(a."group")) BETWEEN 1 AND 40, false)
   OR NOT coalesce(length(trim(a.title)) BETWEEN 1 AND 300, false)
   OR json_type(a.params) IS DISTINCT FROM 'OBJECT'
   OR coalesce(a.result NOT IN ('pending', 'done', 'failed', 'waiting'), false)
   OR coalesce(a.authorized NOT IN ('pre', 'approved'), false)
   OR a.mode NOT IN ('auto', 'ask')
UNION ALL
SELECT 'proposal ' || proposal_id || ' action ' || n || ': its mode is ' || coalesce(policy, 'never') || ' by the board setup'
FROM new_action
WHERE CASE WHEN coalesce(policy, 'never') = 'never'
           THEN mode <> 'ask' OR selected OR result IS DISTINCT FROM 'failed' OR reason IS NULL OR authorized IS NOT NULL
           ELSE mode <> policy OR result IS NOT NULL OR authorized IS NOT NULL END
UNION ALL
SELECT 'proposal ' || a.proposal_id || ' action ' || a.n || ': only a person approves an action'
FROM proposal_actions a JOIN actor u ON true
WHERE a.authorized_at = now() AND a.authorized = 'approved' AND NOT starts_with(u.id, 'user:')
UNION ALL
SELECT 'proposal ' || a.proposal_id || ' action ' || a.n || ': runs without asking only under an auto rule of the board setup'
FROM proposal_actions a JOIN actor u ON true JOIN setting s ON true
LEFT JOIN action_policy p ON p.kind = a.kind AND p.target = a.target
WHERE a.authorized_at = now() AND a.authorized = 'pre'
  AND (u.id IS DISTINCT FROM s.agent OR p.mode IS DISTINCT FROM 'auto')
UNION ALL
SELECT 'proposal ' || a.proposal_id || ' action ' || a.n || ': the board setup does not allow it'
FROM proposal_actions a LEFT JOIN action_policy p ON p.kind = a.kind AND p.target = a.target
WHERE a.authorized_at = now() AND coalesce(p.mode, 'never') = 'never'
UNION ALL
SELECT 'proposal ' || proposal_id || ' action ' || n || ': runs only once authorized'
FROM proposal_actions WHERE result IN ('pending', 'done', 'waiting') AND authorized IS NULL
UNION ALL
-- An authorization binds to what was authorized: whoever authorizes writes a log row
-- (key action:<proposal>:<n>) with the digest of the action's kind, target, title
-- and params, as a person (approved) or the board agent (pre). An action changed
-- after that, or authorized without such a row, is refused in every later batch.
SELECT 'proposal ' || a.proposal_id || ' action ' || a.n || ': changed after it was authorized, or authorized by no one'
FROM proposal_actions a JOIN setting s ON true
WHERE a.authorized IS NOT NULL AND NOT EXISTS (
  SELECT 1 FROM log l
  WHERE l.kind = 'authorized' AND l.key = 'action:' || a.proposal_id || ':' || a.n
    AND l.text = a.authorized || ':' || md5(concat_ws('|', a.kind, a.target, a.title, CAST(a.params AS VARCHAR)))
    AND CASE a.authorized WHEN 'approved' THEN starts_with(l.actor, 'user:') ELSE l.actor = s.agent END)
UNION ALL
SELECT 'log: authorized action ' || l.key || ' no longer exists'
FROM log l WHERE l.kind = 'authorized'
  AND l.key NOT IN (SELECT 'action:' || proposal_id || ':' || n FROM proposal_actions)
UNION ALL
SELECT 'log: a row of this batch names another actor than ' || u.id
FROM log l JOIN actor u ON true WHERE l."at" = now() AND l.actor IS DISTINCT FROM u.id
UNION ALL
-- An item without a collected origin (item:<proposal>:<n>) exists only through its
-- applied item.create action.
SELECT 'item ' || i.id || ': created without an applied item.create action'
FROM items i
WHERE starts_with(i.id, 'item:') AND NOT EXISTS (
  SELECT 1 FROM proposal_actions a
  WHERE a.item_id = i.id AND a.kind = 'item.create' AND a.result = 'done')
UNION ALL
SELECT 'proposal ' || a.proposal_id || ' action ' || a.n || ': only the agent of target ' || a.target || ' records its result'
FROM proposal_actions a JOIN actor u ON true JOIN setting s ON true LEFT JOIN target t ON t.id = a.target
WHERE a.done_at = now() AND a.result IN ('done', 'waiting')
  AND u.id IS DISTINCT FROM CASE WHEN a.target = 'board' THEN s.agent ELSE t.agent END
UNION ALL
SELECT 'staged item ' || coalesce(key, '?') || ': unknown status ' || coalesce(kind, '?') || '/' || coalesce(status, '?')
FROM staged WHERE mapped_lane IS NULL
UNION ALL
SELECT 'staged item ' || coalesce(key, '?') || ': needs a key, a title of 1 to 300 characters, a summary of at most 500 and an https url'
FROM staged
WHERE key IS NULL OR length(key) > 512 OR NOT coalesce(length(trim(title)) BETWEEN 1 AND 300, false)
   OR length(summary_md) > 500 OR (url IS NOT NULL AND NOT starts_with(url, 'https://'))
UNION ALL
SELECT 'staged item ' || coalesce(key, '?') || ' of source ' || coalesce(source, '?') || ': ' || problem
FROM staged WHERE problem IS NOT NULL
UNION ALL
SELECT 'staged event ' || coalesce(id, '?') || ': needs an id, a start, a title of 1 to 300 characters and an https url'
FROM stage_calendar
WHERE id IS NULL OR starts_at IS NULL OR NOT coalesce(length(trim(title)) BETWEEN 1 AND 300, false)
   OR (url IS NOT NULL AND NOT starts_with(url, 'https://'))
UNION ALL
SELECT 'source ' || coalesce(c.src->>'id', '?') || ': a transform is one SELECT over result.data'
FROM (SELECT unnest(from_json(coalesce((SELECT value FROM meta WHERE key = 'sources'), '[]'), '["json"]')) AS src) c
WHERE (c.src->'collect'->>'transform') IS NOT NULL
  AND ((c.src->'collect'->>'kind') IS DISTINCT FROM 'program'
       OR NOT regexp_matches(c.src->'collect'->>'transform', '^\s*(select|with)\s', 'i')
       OR contains(c.src->'collect'->>'transform', ';'))
UNION ALL
SELECT 'source ' || coalesce(c.src->>'id', '?') || ': args are fixed arguments of a program tool, an object'
FROM (SELECT unnest(from_json(coalesce((SELECT value FROM meta WHERE key = 'sources'), '[]'), '["json"]')) AS src) c
WHERE (c.src->'collect'->'args') IS NOT NULL
  AND ((c.src->'collect'->>'kind') IS DISTINCT FROM 'program' OR json_type(c.src->'collect'->'args') <> 'OBJECT')
UNION ALL
-- Each key belongs to one source: no prefix may start another source's prefix.
SELECT 'sources ' || a.id || ' and ' || b.id || ': key prefixes ' || a.prefix || ' and ' || b.prefix || ' overlap; give each source its own key_prefix'
FROM (SELECT s->>'id' AS id, coalesce(s->>'key_prefix', (s->>'system') || ':') AS prefix
      FROM (SELECT unnest(from_json(coalesce((SELECT value FROM meta WHERE key = 'sources'), '[]'), '["json"]')) AS s)) a
JOIN (SELECT s->>'id' AS id, coalesce(s->>'key_prefix', (s->>'system') || ':') AS prefix
      FROM (SELECT unnest(from_json(coalesce((SELECT value FROM meta WHERE key = 'sources'), '[]'), '["json"]')) AS s)) b
  ON a.id < b.id AND (starts_with(a.prefix, b.prefix) OR starts_with(b.prefix, a.prefix))
UNION ALL
SELECT 'lanes: ' || coalesce(l->>'kind', '?') || '/' || coalesce(l->>'status', '?') || ' needs a kind, a status and a lane of needs_you, waiting, watch or done'
FROM (SELECT unnest(from_json(coalesce((SELECT value FROM meta WHERE key = 'lanes'), '[]'), '["json"]')) AS l)
WHERE coalesce(length(l->>'kind'), 0) = 0 OR coalesce(length(l->>'status'), 0) = 0
   OR coalesce(l->>'lane' NOT IN ('needs_you', 'waiting', 'watch', 'done'), true)
UNION ALL
-- Collectors use `unknown` when evidence is missing: it must never close an item.
SELECT 'lanes: ' || coalesce(l->>'kind', '?') || '/unknown must stay on the board, not in lane done'
FROM (SELECT unnest(from_json(coalesce((SELECT value FROM meta WHERE key = 'lanes'), '[]'), '["json"]')) AS l)
WHERE (l->>'status') = 'unknown' AND (l->>'lane') = 'done'
UNION ALL
SELECT 'source ' || coalesce(c.src->>'id', '?') || ': only the board agent reads sources'
FROM (SELECT unnest(from_json(coalesce((SELECT value FROM meta WHERE key = 'sources'), '[]'), '["json"]')) AS src) c
WHERE (c.src->>'agent') IS DISTINCT FROM (SELECT value FROM meta WHERE key = 'agent')
UNION ALL
SELECT 'target ' || coalesce(t.id, '?') || ': its agent must be the board agent or one of the agents that may start work'
FROM target t JOIN setting s ON true
WHERE t.agent IS DISTINCT FROM s.agent AND NOT list_contains(s.workers, t.agent)
UNION ALL
SELECT 'target ' || coalesce(id, '?') || ': needs its own ID other than board and a type of tickets, notes, chat or mail (a journal target needs a Journal grant the board cannot check yet)'
FROM target
WHERE id IS NULL OR id = 'board' OR type NOT IN ('tickets', 'notes', 'chat', 'mail')
   OR (SELECT count(*) FROM target o WHERE o.id = target.id) > 1
UNION ALL
SELECT 'authorize: ' || coalesce(r->>'kind', '?') || ' needs a known kind, a known target and a mode of auto, ask or never'
FROM (SELECT unnest(from_json(authorize, '["json"]')) AS r FROM setting)
WHERE CAST(r->>'kind' AS VARCHAR) NOT IN (SELECT kind FROM action_policy)
   OR coalesce(CAST(r->>'mode' AS VARCHAR) NOT IN ('auto', 'ask', 'never'), true)
   OR ((r->>'target') IS NOT NULL AND CAST(r->>'target' AS VARCHAR) NOT IN (SELECT target FROM action_policy))
UNION ALL
SELECT 'the status vocabulary is fixed'
WHERE (SELECT md5(string_agg(kind || '/' || status || '/' || lane || '/' || CAST(final AS VARCHAR), ','
                              ORDER BY kind, status)) FROM status_lanes)
      IS DISTINCT FROM '9dd8bafe5bd55a2987124954d8cd2282';
