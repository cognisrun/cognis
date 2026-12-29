-- How each action kind may run in each target (docs/specs/work-board-v2.md §2–§4).
-- targets: `board` (implicit), the setup's `targets` (meta 'targets') and one target
-- `source:<id>` of type `source` per source that offers verbs (w.source_verbs). A kind
-- runs only in a target of the types it acts in (cognis/core/work_actions.py,
-- WORK_ACTION_TARGET_TYPES; a unit test keeps this list equal to it). The mode
-- comes from the setup's `authorize` rules (meta 'authorize'): a rule for the kind
-- and the target wins over a rule for the kind alone; the later of two equal rules
-- wins; without a rule the mode is `ask`. `pipeline.start` is `never` until the
-- board's pipelines run (0.2.2). The guard checks every proposal action the batch
-- writes against this view, and the apply steps read it again when they act.
CREATE OR REPLACE VIEW w.action_policy AS
WITH kinds AS (
  SELECT * FROM (VALUES
    ('item.create', ['board']), ('item.update', ['board']), ('item.link', ['board']),
    ('item.plan', ['board']), ('pipeline.start', ['board']), ('promise.add', ['board']),
    ('watch.add', ['board']), ('record.create', ['records']), ('record.update', ['records']),
    ('source.action', ['source']), ('note.write', ['notes']), ('message.draft', ['chat', 'mail']),
    ('message.send', ['chat', 'mail']), ('journal.capture', ['journal'])
  ) k(kind, types)
),
targets AS (
  SELECT 'board' AS id, 'board' AS type
  UNION ALL
  SELECT CAST(t->>'id' AS VARCHAR), CAST(t->>'type' AS VARCHAR)
  FROM (SELECT unnest(from_json(coalesce((SELECT value FROM meta WHERE key = 'targets'), '[]'), '["json"]')) AS t)
  UNION ALL
  SELECT DISTINCT 'source:' || source, 'source' FROM source_verbs
),
rules AS (
  SELECT CAST(r->>'kind' AS VARCHAR) AS kind, CAST(r->>'target' AS VARCHAR) AS target,
         CAST(r->>'mode' AS VARCHAR) AS mode, i
  FROM (SELECT unnest(a) AS r, generate_subscripts(a, 1) AS i
        FROM (SELECT from_json(coalesce((SELECT value FROM meta WHERE key = 'authorize'), '[]'), '["json"]') AS a))
),
ruled AS (
  SELECT k.kind, t.id AS target, t.type, list_contains(k.types, t.type) AS fits,
         coalesce((SELECT arg_max(r.mode, r.i) FROM rules r WHERE r.kind = k.kind AND r.target = t.id),
                  (SELECT arg_max(r.mode, r.i) FROM rules r WHERE r.kind = k.kind AND r.target IS NULL),
                  'ask') AS ruled
  FROM kinds k CROSS JOIN targets t
)
SELECT kind, target, type,
       CASE WHEN kind = 'pipeline.start' OR NOT fits THEN 'never' ELSE ruled END AS mode,
       CASE WHEN NOT fits THEN 'this target does not take this action'
            WHEN kind = 'pipeline.start' THEN 'available after the next board update'
            WHEN ruled = 'never' THEN 'not allowed by the board setup'
       END AS reason
FROM ruled
