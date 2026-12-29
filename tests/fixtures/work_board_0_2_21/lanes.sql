-- The effective vocabulary (docs/specs/work-board-v2.md §14, §15). The core knows
-- no kind: every kind, status, link role, attribute, area and source action comes
-- from the selected presets (meta 'presets', in order; a setup made before 0.2.1
-- without its own choice uses meta 'upgraded_presets', which the ledger upgrade
-- writes) and then the setup's own `kinds`, `lanes`, `areas` and `sources[].actions`.
-- A later entry for the same kind/status, area or verb wins; an entry without a
-- definition, label or severity keeps the earlier one. Presets are package files the
-- setup copies into meta as 'preset_<id>'; a preset too large for one settings value
-- keeps more of its kinds in parts, 'preset_<id>/<part>' ({"kinds": [...]}), which
-- follow its own kinds in part order. Without a preset a setup has only the
-- kinds it declares itself. A label is an object by language; a setup's plain
-- string label becomes {"any": text}, which the board shows in every language.
CREATE OR REPLACE VIEW w.vocab_presets AS
WITH cfg AS (
  SELECT nullif(max(value) FILTER (WHERE key = 'presets'), 'null') AS presets,
         max(value) FILTER (WHERE key = 'upgraded_presets') AS upgraded
  FROM meta
),
ids AS (
  SELECT unnest(a) AS id, generate_subscripts(a, 1) AS i
  FROM (SELECT from_json(coalesce(presets, upgraded, '[]'), '["varchar"]') AS a FROM cfg)
),
parts AS (
  SELECT ids.id, list(TRY_CAST(m.value AS JSON)->'kinds' ORDER BY m.key) AS kinds
  FROM ids JOIN meta m ON starts_with(m.key, 'preset_' || ids.id || '/')
  GROUP BY 1
)
SELECT ids.id, ids.i,
       CASE WHEN p.kinds IS NULL OR TRY_CAST(m.value AS JSON) IS NULL THEN TRY_CAST(m.value AS JSON)
            ELSE json_merge_patch(TRY_CAST(m.value AS JSON), json_object('kinds', flatten(
                   list_transform([coalesce(TRY_CAST(m.value AS JSON)->'kinds', '[]')] || p.kinds,
                                  k -> from_json(coalesce(k, '[]'), '["json"]'))))) END AS preset
FROM ids LEFT JOIN meta m ON m.key = 'preset_' || ids.id LEFT JOIN parts p ON p.id = ids.id;

-- Kind definitions in order of precedence (rank): presets, then the setup's kinds.
CREATE OR REPLACE VIEW w.vocab_kind_entries AS
SELECT i * 1000 + j AS rank, k
FROM (SELECT i, unnest(a) AS k, generate_subscripts(a, 1) AS j
      FROM (SELECT i, from_json(coalesce(preset->'kinds', '[]'), '["json"]') AS a FROM vocab_presets))
UNION ALL
SELECT 1000000 + j, k
FROM (SELECT unnest(a) AS k, generate_subscripts(a, 1) AS j
      FROM (SELECT from_json(coalesce((SELECT value FROM meta WHERE key = 'kinds'), '[]'), '["json"]') AS a));

-- Every kind with its family (task, request, commitment, thread, meeting, signal,
-- document, update), label (an object by language, or a plain text for every
-- language; `many` is the plural an Updates story of several uses) and
-- icon (a name of the board's icon set; a row of the kind shows it). person_is:
-- which column names the person on a collected item of the kind, `owner` (their own
-- item) or `waiting_on` (a request of them); the guard refuses an item with the two
-- swapped (w.staged). evidence: what a collector reads first and what each status
-- needs (plan.sql puts it before the kind's pairs). fingerprint_attrs: the `attrs`
-- keys whose change is a change of the item (w.staged's fingerprint), besides
-- board_status, which counts for every kind.
CREATE OR REPLACE VIEW w.kind_defs AS
SELECT CAST(k->>'kind' AS VARCHAR) AS kind,
       arg_max(CAST(k->>'family' AS VARCHAR), rank) FILTER (WHERE (k->>'family') IS NOT NULL) AS family,
       arg_max(CASE json_type(k->'label') WHEN 'VARCHAR' THEN json_object('any', k->>'label') ELSE k->'label' END, rank)
         FILTER (WHERE (k->'label') IS NOT NULL) AS label,
       arg_max(CAST(k->>'icon' AS VARCHAR), rank) FILTER (WHERE (k->>'icon') IS NOT NULL) AS icon,
       arg_max(CASE json_type(k->'many') WHEN 'VARCHAR' THEN json_object('any', k->>'many') ELSE k->'many' END, rank)
         FILTER (WHERE (k->'many') IS NOT NULL) AS many,
       arg_max(CAST(k->>'person_is' AS VARCHAR), rank) FILTER (WHERE (k->>'person_is') IS NOT NULL) AS person_is,
       arg_max(CAST(k->>'evidence' AS VARCHAR), rank) FILTER (WHERE (k->>'evidence') IS NOT NULL) AS evidence,
       arg_max(from_json(k->'fingerprint_attrs', '["varchar"]'), rank) FILTER (WHERE json_type(k->'fingerprint_attrs') = 'ARRAY') AS fingerprint_attrs
FROM vocab_kind_entries
GROUP BY 1;

-- The kind/status -> lane vocabulary, each pair with a one-line definition and the
-- evidence it needs (the skill collectors get it in their instructions), its
-- severity and label. The setup's `lanes` entries ({kind, status, lane,
-- definition?, severity?}) come last. Every kind (of the vocabulary or a source's
-- `kinds`) also has `unknown` in lane watch, for an item whose status the collector
-- cannot read, unless the setup maps it itself. Lane 'done' closes an item. The merge
-- alone writes the statuses `gone` (a complete read of the source no longer has the
-- object) and `expired` (an update older than curation.update_expire_days); both are
-- done for every kind and no collector stages them.
CREATE OR REPLACE VIEW w.lane_map AS
WITH entries AS (
  SELECT e.rank * 100 + s.n AS rank, CAST(e.k->>'kind' AS VARCHAR) AS kind, s.st
  FROM vocab_kind_entries e,
       LATERAL (SELECT unnest(a) AS st, generate_subscripts(a, 1) AS n
                FROM (SELECT from_json(coalesce(e.k->'statuses', '[]'), '["json"]') AS a)) s
  UNION ALL
  SELECT 1000000000 + n, CAST(st->>'kind' AS VARCHAR), st
  FROM (SELECT unnest(a) AS st, generate_subscripts(a, 1) AS n
        FROM (SELECT from_json(coalesce((SELECT value FROM meta WHERE key = 'lanes'), '[]'), '["json"]') AS a))
),
pairs AS (
  SELECT kind, CAST(st->>'status' AS VARCHAR) AS status,
         arg_max(CAST(st->>'lane' AS VARCHAR), rank) FILTER (WHERE (st->>'lane') IS NOT NULL) AS lane,
         arg_max(CAST(st->>'definition' AS VARCHAR), rank) FILTER (WHERE (st->>'definition') IS NOT NULL) AS definition,
         arg_max(CAST(st->>'severity' AS VARCHAR), rank) FILTER (WHERE (st->>'severity') IS NOT NULL) AS severity,
         arg_max(CASE json_type(st->'label') WHEN 'VARCHAR' THEN json_object('any', st->>'label') ELSE st->'label' END, rank)
           FILTER (WHERE (st->'label') IS NOT NULL) AS label,
         -- How a row in the status looks: its own icon (a merged change,
         -- a draft) and tint (one of the board's hues); both fall back to the kind's.
         arg_max(CAST(st->>'icon' AS VARCHAR), rank) FILTER (WHERE (st->>'icon') IS NOT NULL) AS icon,
         arg_max(CAST(st->>'tint' AS VARCHAR), rank) FILTER (WHERE (st->>'tint') IS NOT NULL) AS tint,
         -- Why a needs_you pair is the person's move (w.reasons), until curation says more.
         arg_max(CAST(st->>'reason' AS VARCHAR), rank) FILTER (WHERE (st->>'reason') IS NOT NULL) AS reason,
         -- An item in the status is old work: the board shows it under cleanup (focus.sql).
         arg_max(TRY_CAST(st->>'cleanup' AS BOOLEAN), rank) FILTER (WHERE (st->>'cleanup') IS NOT NULL) AS cleanup,
         -- The Kanban column (w.board_columns) an item in the status sits in.
         arg_max(CAST(st->>'column' AS VARCHAR), rank) FILTER (WHERE (st->>'column') IS NOT NULL) AS board_column,
         -- An item idle this long in the status is old work: it sits in the Backlog
         -- column (w.kanban) however its source's board files it.
         arg_max(TRY_CAST(st->>'backlog_after_days' AS INTEGER), rank)
           FILTER (WHERE (st->>'backlog_after_days') IS NOT NULL) AS backlog_after_days,
         -- The lane comes from the setup's own `kinds` or `lanes` entry, not a preset.
         arg_max(rank >= 100000000, rank) FILTER (WHERE (st->>'lane') IS NOT NULL) AS setup_lane
  FROM entries GROUP BY ALL
),
kinds AS (SELECT kind FROM kind_defs UNION SELECT kind FROM pairs),
complete AS (
  SELECT * FROM pairs
  UNION ALL
  SELECT k.kind, 'unknown', 'watch',
         'the item exists but the evidence for any other status is missing or unreadable', NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL, NULL
  FROM kinds k WHERE NOT EXISTS (SELECT 1 FROM pairs p WHERE p.kind = k.kind AND p.status = 'unknown')
  UNION ALL
  SELECT k.kind, g.status, 'done', g.definition, NULL, g.label, NULL, 'gray', NULL, NULL, 'done', NULL, NULL
  FROM kinds k, (VALUES
    ('gone', 'a complete read of its source no longer has it', json_object('en', 'No longer in source', 'cs', 'Už není ve zdroji')),
    ('expired', 'an update older than the board keeps updates', json_object('en', 'Expired', 'cs', 'Vypršelo'))) g(status, definition, label)
  -- A vocabulary that has the status itself keeps its own pair.
  WHERE NOT EXISTS (SELECT 1 FROM pairs p WHERE p.kind = k.kind AND p.status = g.status)
)
-- needs_you means the person's move for a stated reason: a preset pair without a
-- reason (w.reasons) is watched instead. The setup's own needs_you pairs keep their
-- lane; without a reason they wait in triage until the curation judges them.
SELECT c.kind, c.status,
       CASE WHEN c.lane = 'needs_you' AND c.reason IS NULL AND NOT coalesce(c.setup_lane, false) THEN 'watch' ELSE c.lane END AS lane,
       coalesce(c.definition, CASE WHEN c.status = 'unknown' THEN 'the item exists but the evidence for any other status is missing or unreadable' END) AS definition,
       c.severity, c.label, d.family, coalesce(c.icon, d.icon) AS icon, c.tint, c.reason,
       coalesce(c.cleanup, false) AS cleanup, c.board_column, c.backlog_after_days
FROM complete c LEFT JOIN kind_defs d ON d.kind = c.kind;

-- The Kanban board's columns in order (§16.5): the setup's `board`, else the last
-- preset's, else the default stages, so a setup without presets has a board too. A
-- status names its column; an item's own board status (attrs.board_status, a
-- project-board field of its source) wins when it names a column by id, label or one
-- of its aliases (the names project boards use for the stage).
CREATE OR REPLACE VIEW w.board_columns AS
WITH chosen AS (
  SELECT coalesce(
    nullif(nullif((SELECT value FROM meta WHERE key = 'board'), 'null'), '[]'),
    (SELECT CAST(preset->'board' AS VARCHAR) FROM vocab_presets WHERE (preset->'board') IS NOT NULL ORDER BY i DESC LIMIT 1),
    '[{"id": "backlog", "label": {"en": "Backlog", "cs": "Zásobník"}},'
    ' {"id": "inbox", "label": {"en": "Inbox", "cs": "Ke zpracování"}},'
    ' {"id": "ready", "label": {"en": "Ready", "cs": "Připraveno"}},'
    ' {"id": "in_progress", "label": {"en": "In progress", "cs": "Rozpracováno"}},'
    ' {"id": "in_review", "label": {"en": "In review", "cs": "V revizi"}},'
    ' {"id": "done", "label": {"en": "Done", "cs": "Hotovo"}}]') AS board
)
SELECT CAST(c->>'id' AS VARCHAR) AS id,
       CASE json_type(c->'label') WHEN 'VARCHAR' THEN json_object('any', c->>'label') ELSE c->'label' END AS label,
       n AS position,
       -- A column's own aliases, else the common names of the default stages.
       coalesce(TRY_CAST(c->'aliases' AS VARCHAR[]), CASE c->>'id'
         WHEN 'backlog' THEN ['Icebox', 'Someday', 'Later']
         WHEN 'inbox' THEN ['Triage', 'New', 'To triage']
         WHEN 'ready' THEN ['Todo', 'To do', 'To-do', 'Planned', 'Next']
         WHEN 'in_progress' THEN ['Doing', 'In development', 'Started', 'Active', 'WIP']
         WHEN 'in_review' THEN ['Review', 'Code review', 'QA', 'Testing', 'Ready for review']
         WHEN 'done' THEN ['Closed', 'Shipped', 'Released', 'Completed', 'Merged']
       END, []) AS aliases
FROM (SELECT unnest(a) AS c, generate_subscripts(a, 1) AS n FROM (SELECT from_json(board, '["json"]') AS a FROM chosen));

-- How a link of a kind relates to its item (§1 roles); a kind a preset does not map
-- takes the role of its family.
CREATE OR REPLACE VIEW w.link_roles AS
WITH mapped AS (
  SELECT CAST(r.key AS VARCHAR) AS kind, arg_max(json_extract_string(r.value, '$'), p.i) AS role
  FROM vocab_presets p, json_each(coalesce(p.preset->'link_roles', '{}')) r
  GROUP BY 1
)
SELECT d.kind,
       coalesce(m.role, CASE d.family WHEN 'signal' THEN 'signal' WHEN 'meeting' THEN 'event'
                                      WHEN 'document' THEN 'document' WHEN 'thread' THEN 'thread'
                                      WHEN 'request' THEN 'thread' ELSE 'related' END) AS role
FROM kind_defs d LEFT JOIN mapped m ON m.kind = d.kind;

-- Source fields a preset maps onto attribute keys, per kind: a staged row's `attrs`
-- gets the key from the field when it has the field but not the key.
CREATE OR REPLACE VIEW w.attr_map AS
SELECT CAST(k.key AS VARCHAR) AS kind, CAST(a.key AS VARCHAR) AS attr,
       arg_max(json_extract_string(a.value, '$'), p.i) AS field
FROM vocab_presets p, json_each(coalesce(p.preset->'attrs', '{}')) k, json_each(k.value) a
GROUP BY 1, 2;

-- A source's own severity values mapped to high, medium or low.
CREATE OR REPLACE VIEW w.severity_map AS
SELECT CAST(s.key AS VARCHAR) AS value, arg_max(json_extract_string(s.value, '$'), p.i) AS severity
FROM vocab_presets p, json_each(coalesce(p.preset->'severity_map', '{}')) s
GROUP BY 1;

-- The plural label of each family (Today's summary rows): presets may rename it.
CREATE OR REPLACE VIEW w.family_labels AS
SELECT CAST(f.key AS VARCHAR) AS family, arg_max(f.value, p.i) AS label
FROM vocab_presets p, json_each(coalesce(p.preset->'families', '{}')) f
GROUP BY 1;

-- The verbs each source offers (source.action, target source:<id>). A source offers
-- only the verbs it lists in `actions`, because only its setup knows that its tool
-- can do them; a preset's source_actions give a listed verb its default label and
-- kinds. The board agent reads every source, so it also acts in them (guard.sql).
CREATE OR REPLACE VIEW w.source_verbs AS
WITH own AS (
  SELECT CAST(s->>'id' AS VARCHAR) AS source, v.v, v.j
  FROM (SELECT unnest(from_json(coalesce((SELECT value FROM meta WHERE key = 'sources'), '[]'), '["json"]')) AS s) src,
       LATERAL (SELECT unnest(a) AS v, generate_subscripts(a, 1) AS j
                FROM (SELECT from_json(coalesce(src.s->'actions', '[]'), '["json"]') AS a)) v
),
preset AS (
  SELECT CAST(v->>'verb' AS VARCHAR) AS verb, arg_max(v->'label', p.i) AS label, arg_max(v->'kinds', p.i) AS kinds
  FROM vocab_presets p, LATERAL (SELECT unnest(from_json(coalesce(p.preset->'source_actions', '[]'), '["json"]')) AS v)
  GROUP BY 1
)
SELECT o.source, CAST(o.v->>'verb' AS VARCHAR) AS verb,
       arg_max(coalesce(CASE json_type(o.v->'label') WHEN 'VARCHAR' THEN json_object('any', o.v->>'label') ELSE o.v->'label' END,
                        p.label, json_object('any', o.v->>'verb')), o.j) AS label,
       arg_max(coalesce(o.v->'kinds', p.kinds, '[]'), o.j) AS kinds,
       (SELECT value FROM meta WHERE key = 'agent') AS agent
FROM own o LEFT JOIN preset p ON p.verb = CAST(o.v->>'verb' AS VARCHAR)
GROUP BY 1, 2;

-- The board's areas (§14.1), in the order an item is matched against them: the
-- setup's `areas`, else the presets' areas (a later preset's area with the same id
-- wins), else the neutral default (signals, one area per source, other). When no
-- area takes the signal family, `signals` comes first, so machine-raised items never
-- mix into the other lists. `other` takes everything else.
CREATE OR REPLACE VIEW w.area_defs AS
WITH own AS (
  SELECT unnest(a) AS area, generate_subscripts(a, 1) AS n
  FROM (SELECT from_json(nullif(nullif((SELECT value FROM meta WHERE key = 'areas'), 'null'), '[]'), '["json"]') AS a)
),
preset AS (
  SELECT CAST(area->>'id' AS VARCHAR) AS id, arg_max(area, rank) AS area, min(rank) AS n
  FROM (SELECT p.i * 1000 + generate_subscripts(a, 1) AS rank, unnest(a) AS area
        FROM (SELECT i, from_json(coalesce(preset->'areas', '[]'), '["json"]') AS a FROM vocab_presets) p)
  GROUP BY 1
),
neutral AS (
  SELECT json_object('id', 'signals',
                     'label', coalesce((SELECT label->'many' FROM family_labels WHERE family = 'signal'),
                                       json_object('en', 'Signals', 'cs', 'Signály')),
                     'match', json_object('families', ['signal']), 'presentation', 'page',
                     'lanes', ['needs_you', 'waiting', 'watch'],
                     'sort', [json_object('column', 'severity', 'dir', 'desc'), json_object('column', 'first_seen_at', 'dir', 'asc')],
                     'today', 'high_collapsed') AS area, 0 AS n
  UNION ALL
  SELECT json_object('id', s->>'id', 'label', json_object('any', s->>'label'),
                     'match', json_object('systems', [s->>'system']), 'presentation', 'tab', 'today', 'all'), n
  FROM (SELECT unnest(a) AS s, generate_subscripts(a, 1) AS n
        FROM (SELECT from_json(coalesce((SELECT value FROM meta WHERE key = 'sources'), '[]'), '["json"]') AS a))
),
chosen AS (
  SELECT area, n FROM own
  UNION ALL
  SELECT area, n FROM preset WHERE NOT EXISTS (SELECT 1 FROM own)
  UNION ALL
  SELECT area, n FROM neutral WHERE NOT EXISTS (SELECT 1 FROM own) AND NOT EXISTS (SELECT 1 FROM preset)
),
with_signals AS (
  SELECT area, n FROM chosen
  UNION ALL
  SELECT area, -1 FROM neutral
  WHERE n = 0 AND NOT EXISTS (
    SELECT 1 FROM chosen WHERE list_contains(from_json(coalesce(area->'match'->'families', '[]'), '["varchar"]'), 'signal'))
)
SELECT CAST(area->>'id' AS VARCHAR) AS id,
       CASE json_type(area->'label') WHEN 'VARCHAR' THEN json_object('any', area->>'label') ELSE area->'label' END AS label,
       coalesce(area->'match', '{}') AS match,
       CAST(coalesce(area->>'presentation', 'tab') AS VARCHAR) AS presentation,
       coalesce(area->'lanes', '["needs_you", "waiting", "watch"]') AS lanes,
       coalesce(area->'sort', '[]') AS sort,
       from_json(coalesce(area->'group_by', '[]'), '["varchar"]') AS group_by,
       CAST(coalesce(area->>'today', 'all') AS VARCHAR) AS today,
       row_number() OVER (ORDER BY n) AS position
FROM with_signals;

-- Why an item needs the person: the closed set every "needs you" row carries (the
-- curate step chooses one, the guard and the curated step refuse any other). Version
-- 1. `weight` orders Next up after the person's own order and the agent's rank;
-- `definition` is the evidence the reason needs (curate.md gets it); `label` is the
-- short chip the row shows. Being involved (commenting, a team or group asked,
-- copied, watching) is never a reason by itself.
CREATE OR REPLACE VIEW w.reasons AS
SELECT * FROM (VALUES
  ('high_severity_signal', 100, 'a machine-raised signal at high severity that is still active; evidence: its state and severity', json_object('en', 'High severity', 'cs', 'Vysoká závažnost')),
  ('due', 95, 'due or overdue within the next working day; evidence: a due date or deadline the source states', json_object('en', 'Due', 'cs', 'Termín')),
  ('requested_of_me', 90, 'a person asked the person personally for a review, approval or answer, not a team or group they belong to; evidence: the request names the person', json_object('en', 'Requested of you', 'cs', 'Žádá vás')),
  ('my_item_blocked', 85, 'the person''s own item has changes requested, is failing or has a conflict; evidence: the person owns it and its state shows the block', json_object('en', 'Yours is blocked', 'cs', 'Vaše vázne')),
  ('ready', 78, 'the person''s own item is ready for its next step and only they can take it (approved and passing: ship it); evidence: the approval and the passing state', json_object('en', 'Ready for you', 'cs', 'Připraveno pro vás')),
  ('asked_me', 80, 'a question or mention addressed to the person that waits on their answer; evidence: the message names or addresses the person and has no later reply from them', json_object('en', 'Asked you', 'cs', 'Ptá se vás')),
  ('decision_pending', 75, 'an agent, a gate or a proposal waits on the person''s decision; evidence: the open gate or proposal', json_object('en', 'Your decision', 'cs', 'Vaše rozhodnutí')),
  ('assigned_to_me', 70, 'assigned to the person and open; evidence: the person is an assignee', json_object('en', 'Assigned', 'cs', 'Přiřazeno vám')),
  ('chase', 60, 'the person''s own item waits on someone else but names nobody, with no activity for the setup''s curation.request_reviewer_after_days working days: ask someone or chase; evidence: an empty waiting_on and the last activity', json_object('en', 'No one on it', 'cs', 'Nikdo na tom')),
  ('unreadable', 55, 'the person''s own item has status unknown (the evidence its status needs could not be read) and no activity for the setup''s curation.request_reviewer_after_days working days: look at it where it lives; evidence: the unknown status and the last activity', json_object('en', 'Status unreadable', 'cs', 'Stav nejde přečíst'))
) r(reason, weight, definition, label);
