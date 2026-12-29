-- Where each open item shows on the board's first screen and in what order. The
-- board agent's curation (curate.md) decides what is the person's move, why and the
-- next step; a curation holds while the item's fingerprint is the one it judged.
-- Deterministic rules bound it: an item the person dropped, finished or snoozed is
-- not shown, one the curation deferred waits in its own group until then; a signal
-- is the person's move only when it started or escalated in the last 24 hours at
-- high severity, or touches something the person owns (else it shows as one line
-- per area), and then competes for Today's top; an item with no activity for
-- curation.cleanup_after_days goes to cleanup; an item that needs the person but
-- has no valid judgement (a reason and a next step for its current fingerprint)
-- waits in triage; outside working days Today's top and Next up keep only signals,
-- urgent items and what is due before the next working day. Within a bucket the
-- person's own order (plan_rank) comes first, then item_priority, then the
-- curation's order.
-- bucket: top (Today's top), next (Next up), more (needs you beyond Next up),
-- triage, signals, deferred, cleanup, waiting, watch; hidden for noise and merged items.
-- item_priority: the person's (prefs), else urgent for a signal that is their move,
-- else the curation's. effective_priority: item_priority, else urgent for Today's
-- top, high for Next up and triage, normal for the rest of what needs them and
-- for waiting on a named person, low for watch, signals and cleanup.
-- firing_days: how long a signal has been open. stale: no activity for
-- curation.stale_days (the curate step reads it).
CREATE OR REPLACE VIEW w.board_focus AS
WITH cfg AS (
  SELECT coalesce(from_json(max(value) FILTER (WHERE key = 'owners'), '["varchar"]'), []) AS owners,
         TRY_CAST(max(value) FILTER (WHERE key = 'curation') AS JSON) AS c,
         coalesce(max(value) FILTER (WHERE key = 'sources'), '[]') AS sources,
         coalesce(TRY_CAST(from_json(TRY_CAST(max(value) FILTER (WHERE key = 'hours') AS JSON)->'days', '["integer"]') AS INTEGER[]),
                  [1, 2, 3, 4, 5]) AS work_days,
         coalesce(max(value) FILTER (WHERE key = 'timezone'), 'UTC') AS zone
  FROM meta
),
day AS (
  SELECT c.*, CAST(timezone(c.zone, now()) AS DATE) AS today FROM cfg c
),
setting AS (
  SELECT owners, sources,
         -- Outside the person's working days only signals and real blockers are
         -- their move: a blocker is due before the next working day starts.
         len(work_days) > 0 AND NOT list_contains(work_days, isodow(today)) AS off_day,
         timezone(zone, CAST(today + CAST(coalesce(list_min(list_filter(range(1, 8), d -> list_contains(work_days, isodow(today + CAST(d AS INTEGER))))), 1) AS INTEGER) AS TIMESTAMP)) AS next_work_start,
         least(greatest(coalesce(TRY_CAST(c->>'top_n' AS INTEGER), 3), 1), 5) AS top_n,
         least(greatest(coalesce(TRY_CAST(c->>'next_up_max' AS INTEGER), 7), 1), 12) AS next_up_max,
         greatest(coalesce(TRY_CAST(c->>'cleanup_after_days' AS INTEGER), 30), 1) AS cleanup_days,
         greatest(coalesce(TRY_CAST(c->>'stale_days' AS INTEGER), 14), 1) AS stale_days,
         (SELECT max(curated_at) FROM curations) AS curated_at
  FROM day
),
src AS (
  SELECT CAST(s->>'id' AS VARCHAR) AS id, CAST(s->>'icon' AS VARCHAR) AS icon
  FROM (SELECT unnest(from_json(sources, '["json"]')) AS s FROM setting)
),
open AS (
  SELECT i.*,
         c.verdict, c.reason AS curated_reason, c.why, c.next_step, c.rank AS curated_rank, c.top,
         c.priority AS curated_priority, c.merge_into, p.priority AS person_priority,
         -- The curation deferred it to a time the item itself names (after a leave, a
         -- holiday); the person's own priority shows it again.
         CASE WHEN c.defer_until > now() AND p.priority IS NULL AND i.family IS DISTINCT FROM 'signal'
              THEN c.defer_until END AS deferred_until,
         c.item_id IS NOT NULL AS curated,
         date_diff('day', coalesce(i.last_activity_at, i.first_seen_at), now()) AS idle_days,
         -- When a signal started: the source's start time, else its last activity, else
          -- when the board first saw it. It escalated at attrs.escalated_at (the sweep sets
          -- it when the severity rises), or when a related signal (same group_key) did.
          CASE WHEN i.family = 'signal' THEN coalesce(TRY_CAST(json_extract_string(i.attrs, '$.started_at') AS TIMESTAMPTZ),
                                                      i.last_activity_at, i.source_updated_at, i.first_seen_at) END AS signal_since,
          CASE WHEN i.family = 'signal' THEN max(TRY_CAST(json_extract_string(i.attrs, '$.escalated_at') AS TIMESTAMPTZ))
                 OVER (PARTITION BY i.family, coalesce(i.group_key, i.id)) END AS escalated_at,
         s.top_n, s.next_up_max, s.cleanup_days, s.stale_days, s.curated_at, s.owners, s.off_day, s.next_work_start
  FROM board_items i
  JOIN setting s ON true
  LEFT JOIN curation c ON c.item_id = i.id AND c.fingerprint = i.fingerprint
  LEFT JOIN prefs p ON p.item_id = i.id
  WHERE i.lane <> 'done'
    AND (i.person_state IS NULL OR (i.person_state = 'done' AND i.fingerprint IS DISTINCT FROM i.person_fingerprint))
    AND coalesce(i.snoozed_until <= now(), true)
),
judged AS (
  SELECT o.*,
         -- The person's priority keeps an item out of watch and cleanup: it stays in its lane.
         -- Waiting on a named other person stays someone else's move whatever the curation said.
         CASE WHEN o.lane = 'waiting' AND coalesce(o.waiting_on, '') <> '' AND NOT list_contains(o.owners, o.waiting_on)
                   AND o.verdict IS DISTINCT FROM 'noise' THEN 'waiting'
              WHEN o.curated AND o.verdict IN ('watch', 'cleanup') AND o.person_priority IS NOT NULL THEN o.lane
              WHEN o.curated THEN CASE WHEN o.verdict = 'actionable' THEN 'needs_you' ELSE o.verdict END
              ELSE o.lane END AS judged_lane,
         CASE WHEN o.curated THEN CASE WHEN o.verdict = 'actionable' THEN o.curated_reason END
              WHEN o.lane = 'needs_you' THEN o.lane_reason END AS reason,
         -- A signal is the person's move only when fresh at high severity or theirs.
          o.family = 'signal' AND NOT coalesce((o.severity = 'high' AND o.signal_since > now() - INTERVAL 24 HOUR)
                                                OR o.escalated_at > now() - INTERVAL 24 HOUR
                                                OR list_contains(o.owners, o.owner), false) AS quiet_signal
  FROM open o
),
prioritized AS (
  -- What the item itself is worth, whatever bucket it lands in: the person's priority,
  -- else urgent for a signal that is the person's move, else the curation's.
  SELECT j.*,
         coalesce(j.person_priority,
                  CASE WHEN j.family = 'signal' AND NOT j.quiet_signal THEN 'urgent' END,
                  CASE WHEN j.verdict = 'actionable' THEN j.curated_priority END) AS item_priority
  FROM judged j
),
placed AS (
  SELECT j.*,
         CASE WHEN j.verdict = 'noise' OR (j.merge_into IS NOT NULL AND j.merge_into <> j.id) THEN 'hidden'
              WHEN j.deferred_until IS NOT NULL THEN 'deferred'
              WHEN j.judged_lane IN ('needs_you', 'watch') AND j.quiet_signal THEN 'signals'
              -- A signal that is the person's move competes for Today's top, judged or not,
              -- and so does one that (or whose related signal) just got worse.
              WHEN j.judged_lane = 'needs_you' AND j.family = 'signal' THEN 'top'
              WHEN j.judged_lane = 'watch' AND j.family = 'signal' AND j.escalated_at > now() - INTERVAL 24 HOUR THEN 'top'
              -- A cleanup verdict only collapses what the source says needs the person, idle
              -- for curation.stale_days, never a signal or work due soon.
              WHEN j.judged_lane = 'cleanup' AND j.lane = 'needs_you' AND j.family IS DISTINCT FROM 'signal'
                   AND j.idle_days >= j.stale_days
                   AND coalesce(j.due_at > now() + INTERVAL 2 DAY, true) THEN 'cleanup'
              -- Old work the source says needs the person goes to cleanup whatever the
              -- curation said, unless the person set its priority or it is due soon.
              WHEN j.lane = 'needs_you' AND j.judged_lane IN ('needs_you', 'watch') AND j.family IS DISTINCT FROM 'signal'
                   AND j.person_priority IS NULL AND j.idle_days >= j.cleanup_days
                   AND coalesce(j.due_at > now() + INTERVAL 2 DAY, true) THEN 'cleanup'
              -- Only the person's own priority puts an unjudged item on Next up.
              WHEN j.judged_lane = 'needs_you' AND j.person_priority IS NULL
                   AND (j.reason IS NULL OR j.why IS NULL OR j.next_step IS NULL) THEN 'triage'
              WHEN j.judged_lane = 'needs_you' AND j.off_day AND j.person_priority IS DISTINCT FROM 'urgent'
                   AND coalesce(j.due_at >= j.next_work_start, true) THEN 'more'
              WHEN j.judged_lane = 'needs_you' AND j.curated AND j.top IS NOT NULL THEN 'top'
              WHEN j.judged_lane = 'needs_you' THEN 'next'
              WHEN j.judged_lane = 'waiting' THEN 'waiting'
              ELSE 'watch'
         END AS placed
  FROM prioritized j
),
ranked AS (
  SELECT p.*,
         row_number() OVER (
           ORDER BY p.plan_rank NULLS LAST,
                    list_position(['urgent', 'high', 'normal', 'low'], p.item_priority) NULLS LAST,
                    p.top NULLS LAST, p.curated_rank NULLS LAST,
                    r.weight DESC NULLS LAST,
                    p.due_at NULLS LAST,
                    p.family = 'signal',
                    p.last_activity_at DESC NULLS LAST, p.first_seen_at DESC, p.id) AS rank
  FROM placed p LEFT JOIN reasons r ON r.reason = p.reason
),
cut AS (
  SELECT r.*,
         CASE WHEN r.placed = 'top' AND row_number() OVER (PARTITION BY r.placed ORDER BY r.rank) > r.top_n THEN 'next'
              ELSE r.placed END AS placed2
  FROM ranked r
),
bucketed AS (
  SELECT c.*,
         CASE WHEN c.placed2 = 'next' AND row_number() OVER (PARTITION BY c.placed2 ORDER BY c.rank) > c.next_up_max
              THEN 'more' ELSE c.placed2 END AS bucket
  FROM cut c
)
SELECT b.*,
       coalesce(b.item_priority,
                CASE WHEN b.bucket = 'top' THEN 'urgent'
                     WHEN b.bucket IN ('next', 'triage') THEN 'high'
                     WHEN b.bucket = 'more' OR (b.bucket = 'waiting' AND coalesce(b.waiting_on, '') <> '') THEN 'normal'
                     ELSE 'low' END) AS effective_priority,
       CASE WHEN b.family = 'signal' THEN greatest(date_diff('hour', b.signal_since, now()) // 24, 0) END AS firing_days,
       coalesce(m.icon, k.icon) AS status_icon, m.tint AS status_tint, src.icon AS source_icon
FROM bucketed b
LEFT JOIN lane_map m ON m.kind = b.kind AND m.status = b.status
LEFT JOIN kind_defs k ON k.kind = b.kind
LEFT JOIN src ON src.id = b.source;

-- The open items the curate step judges, most in need first: new or changed since
-- their curation, then the rest of the open board, at most curation.budget rows.
CREATE OR REPLACE VIEW w.curate_input AS
SELECT f.id, f.title, f.kind, f.family, f.status, f.lane, f.lane_reason, f.owner, f.waiting_on, f.last_actor,
       f.last_comment, f.asks_me, f.escalated_at, f.due_at, f.severity, f.area, f.source, f.url, f.summary_md, f.first_seen_at, f.last_activity_at,
       f.idle_days, f.idle_days >= f.stale_days AS stale, f.curated, f.verdict, f.curated_reason AS reason, f.why, f.next_step, f.bucket
FROM board_focus f
ORDER BY f.curated, f.rank
LIMIT (SELECT least(greatest(coalesce(TRY_CAST(TRY_CAST(max(value) AS JSON)->>'budget' AS INTEGER), 120), 10), 300) FROM meta WHERE key = 'curation');
