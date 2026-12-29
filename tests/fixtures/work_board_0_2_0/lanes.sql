-- The effective kind/status -> lane vocabulary, each pair with a one-line
-- definition and the evidence it needs; the skill collectors get it in their
-- instructions. status_lanes holds the package's defaults and never changes; the
-- setup's `lanes` (meta 'lanes', a JSON list of {kind, status, lane, definition?})
-- adds pairs or overrides a default pair; when it lists one pair twice, the later
-- entry wins. An override without a definition keeps the default one. Every kind
-- (of the defaults, the overrides or a source's `kinds`) also has `unknown` in
-- lane watch, for an item whose status the collector cannot read, unless the
-- setup maps it itself. Lane 'done' closes an item.
CREATE OR REPLACE VIEW w.lane_map AS
WITH custom AS (
  SELECT CAST(l->>'kind' AS VARCHAR) AS kind, CAST(l->>'status' AS VARCHAR) AS status,
         arg_max(CAST(l->>'lane' AS VARCHAR), i) AS lane,
         arg_max_null(CAST(l->>'definition' AS VARCHAR), i) AS definition
  FROM (SELECT unnest(a) AS l, generate_subscripts(a, 1) AS i
        FROM (SELECT from_json(value, '["json"]') AS a FROM meta WHERE key = 'lanes'))
  GROUP BY ALL
),
defined (kind, status, definition) AS (VALUES
  ('pr', 'draft', 'marked as a draft; evidence: the draft flag'),
  ('pr', 'waiting_review', 'open, not a draft, no review decision yet; evidence: the review state'),
  ('pr', 'changes_requested', 'a reviewer asked for changes that are still open; evidence: the review state'),
  ('pr', 'approved_green', 'approved and every required check passes; evidence: an approving review and the check results read as passing'),
  ('pr', 'approved_failing', 'approved but a required check fails; evidence: an approving review and a failing check result'),
  ('pr', 'dirty_conflict', 'cannot merge because it conflicts with its base; evidence: the mergeable state'),
  ('pr', 'merged', 'merged; evidence: the merged state'),
  ('pr', 'closed', 'closed without merging; evidence: the closed state'),
  ('review_request', 'requested', 'the person is asked to review and has not yet; evidence: a pending request naming them'),
  ('review_request', 'submitted', 'the person submitted the review; evidence: their review'),
  ('issue', 'open', 'open and not assigned to the person; evidence: the state and assignees'),
  ('issue', 'assigned_me', 'open and assigned to the person; evidence: the assignees'),
  ('issue', 'stale', 'assigned to the person with no recent activity; evidence: the last activity date'),
  ('issue', 'in_progress', 'someone else is working on it; evidence: an in-progress state, assignee or linked work'),
  ('issue', 'closed', 'closed; evidence: the closed state'),
  ('ask', 'unanswered', 'someone asked the person, who has not replied; evidence: the ask and no later reply from the person'),
  ('ask', 'waiting_reply', 'the person wrote last and waits for an answer; evidence: the person''s message is the latest'),
  ('ask', 'answered', 'answered; evidence: the reply'),
  ('ask', 'dropped', 'no longer needed; evidence: the thread was closed or withdrawn'),
  ('alert', 'firing_critical', 'firing at critical severity; evidence: the alert state and severity'),
  ('alert', 'firing_warning', 'firing below critical severity; evidence: the alert state and severity'),
  ('alert', 'resolved', 'no longer firing; evidence: the resolved state'),
  ('meeting', 'prep_needed', 'an upcoming meeting the person must prepare for; evidence: the invite and an open preparation ask'),
  ('meeting', 'scheduled', 'an upcoming meeting with nothing to prepare; evidence: the invite'),
  ('meeting', 'done', 'the meeting is over; evidence: its end time has passed'),
  ('deploy', 'failed', 'a deployment failed; evidence: its failed status'),
  ('deploy', 'succeeded', 'a deployment succeeded; evidence: its succeeded status')
),
base AS (
  SELECT kind, status, lane, definition FROM custom
  UNION ALL
  SELECT d.kind, d.status, d.lane, NULL FROM status_lanes d
  WHERE NOT EXISTS (SELECT 1 FROM custom c WHERE c.kind = d.kind AND c.status = d.status)
),
kinds AS (
  SELECT kind FROM base
  UNION
  SELECT CAST(unnest(from_json(s->'kinds', '["varchar"]')) AS VARCHAR)
  FROM (SELECT unnest(from_json(value, '["json"]')) AS s FROM meta WHERE key = 'sources')
),
entries AS (
  SELECT * FROM base
  UNION ALL
  SELECT k.kind, 'unknown', 'watch', NULL FROM kinds k
  WHERE NOT EXISTS (SELECT 1 FROM base b WHERE b.kind = k.kind AND b.status = 'unknown')
)
SELECT e.kind, e.status, e.lane,
       coalesce(e.definition, d.definition,
                CASE WHEN e.status = 'unknown' THEN 'the item exists but the evidence for any other status is missing or unreadable' END) AS definition
FROM entries e LEFT JOIN defined d ON d.kind = e.kind AND d.status = e.status
