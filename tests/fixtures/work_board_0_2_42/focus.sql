-- The merges the curation judged (curation.merge_into), and whether each still holds;
-- Today, the Board and Updates read them here. A merge lapses, so the work stays on
-- the board, when the item it merged into left its source (every link is gone or
-- expired, the merge step's statuses) and the person had not finished or dropped it,
-- or when a later judgement merged that item, still open, back into this one. A Done
-- counts while the state it finished is the last one judged: work that reopened after
-- it was judged again in its new state (person_at also moves with a snooze).
CREATE OR REPLACE VIEW w.merges AS
SELECT c.item_id, c.fingerprint, c.merge_into,
       CASE WHEN k.lane = 'done'
            THEN (k.person_state IS NULL OR (k.person_state = 'done' AND coalesce(b.fingerprint <> k.person_fingerprint, false)))
                 AND coalesce((SELECT bool_and(l.state IN ('gone', 'expired')) FROM links l WHERE l.item_id = k.id), false)
            ELSE (k.person_state IS NULL OR (k.person_state = 'done' AND k.fingerprint IS DISTINCT FROM k.person_fingerprint))
                 AND b.fingerprint = k.fingerprint AND b.merge_into = c.item_id
                 AND coalesce(b.curated_at > c.curated_at OR (b.curated_at = c.curated_at AND b.item_id > c.item_id), false)
       END IS TRUE AS lapsed
FROM curation c JOIN items k ON k.id = c.merge_into LEFT JOIN curation b ON b.item_id = k.id
WHERE c.merge_into <> c.item_id;

-- Where each open item shows on the board's first screen and in what order. The
-- board agent's curation (curate.md) decides what is the person's move, why and the
-- next step; a curation holds while the item's fingerprint is the one it judged.
-- Deterministic rules bound it: an item the person dropped, finished or snoozed is
-- not shown, one the curation deferred waits in its own group until then; a signal
-- is the person's move only with the reason high_severity_signal, from the curation
-- or from the escalation rule (started at high severity, or it or a related signal
-- got worse, in the last 24 hours), and only when it passes signals.promote_only;
-- then it competes for Today's top, else it shows in its area's one collapsed line
-- without a priority of its own; an item with no activity for
-- curation.cleanup_after_days, or in a status the vocabulary marks as cleanup, goes
-- to cleanup; an item tracked elsewhere (the person's Tracked, a journal link, or one the
-- curation found) goes to watch; an item that needs the person but
-- has no valid judgement (a reason and a next step for its current fingerprint)
-- waits in triage; outside working days Today's top and Next up keep only signals,
-- urgent items and what is due before the next working day. Within a bucket the
-- person's own order (plan_rank) comes first, then item_priority, then the
-- curation's order.
-- bucket: top (Today's top), next (Next up), more (needs you beyond Next up),
-- triage, signals, deferred, cleanup, waiting, watch; hidden for noise, merged and
-- repeated items; update for the update family (never on Today). One piece of work shows once (the merge already keeps one request
-- per conversation): of the items linked to one Journal item only the one the person
-- touched (priority, place, plan), else the latest, shows; the others are hidden like
-- the items the curation merges into another, unless the person set their priority
-- or place.
-- Where the person moved an item (prefs.place: top, next, more, watch) wins over all
-- but merged items (a deferred one too), comes first in that bucket and is never cut
-- from Today's top or Next up by their size.
-- item_priority: the person's (prefs), else urgent for a signal that is their move,
-- else the curation's (none for any other signal). effective_priority: item_priority, else urgent for Today's
-- top, high for Next up and triage, normal for the rest of what needs them and
-- for waiting on a named person, low for watch, signals and cleanup.
-- firing_days: how long a signal has been open. stale: no activity for
-- curation.stale_days (the curate step reads it).
-- bucket_until: the next time a time rule could move this row (a signal's 24-hour
-- window or its next firing day, a deferral ending, due in two days); day changes
-- and snoozes ending are in w.focus_state_live.
-- For the Areas page: in_area (its lane is one of its area's lanes), area_grouped (the area
-- has group_by keys), area_rank (its place in the area's own sort, flapping signals
-- last), flapping (a signal closed at least twice in the last day and open again) and
-- offers (the verbs its sources offer on it with the objects each acts on, w.source_verbs).
-- on_today: whether Today shows it, by its area's `today`: all of it, only what is urgent
-- (high_collapsed: high severity, or high or urgent priority, as a signal that is the
-- person's move has)
-- or nothing (none). What the person prioritised, placed or planned always shows. An item
-- Today leaves out takes no place in Today's top or Next up.
-- This is the live computation. Pages read w.board_focus, the copy that every write
-- refreshes (refresh.json): an evaluation pins memory for each of this view's dozens
-- of joins, far more than a page may use.
CREATE OR REPLACE VIEW w.focus_live AS
WITH cfg AS (
  SELECT coalesce(from_json(max(value) FILTER (WHERE key = 'owners'), '["varchar"]'), []) AS owners,
         TRY_CAST(max(value) FILTER (WHERE key = 'curation') AS JSON) AS c,
         coalesce(max(value) FILTER (WHERE key = 'sources'), '[]') AS sources,
         coalesce(TRY_CAST(from_json(TRY_CAST(max(value) FILTER (WHERE key = 'hours') AS JSON)->'days', '["integer"]') AS INTEGER[]),
                  [1, 2, 3, 4, 5]) AS work_days,
         coalesce(max(value) FILTER (WHERE key = 'timezone'), 'UTC') AS zone,
         TRY_CAST(max(value) FILTER (WHERE key = 'signals') AS JSON)->'promote_only' AS promote
  FROM meta
),
day AS (
  SELECT c.*, CAST(timezone(c.zone, now()) AS DATE) AS today FROM cfg c
),
setting AS (
  SELECT owners, sources,
         -- signals.promote_only: which signals may be promoted at all, by an attribute's
         -- values or by labels (either one matching); none set means every signal.
         nullif(trim(CAST(promote->>'attribute' AS VARCHAR)), '') AS promote_attr,
         list_transform(coalesce(from_json(promote->'values', '["varchar"]'), []), v -> lower(v)) AS promote_values,
         list_transform(coalesce(from_json(promote->'labels', '["varchar"]'), []), v -> lower(v)) AS promote_labels,
         -- Outside the person's working days only signals and real blockers are
         -- their move: a blocker is due before the next working day starts.
         len(work_days) > 0 AND NOT list_contains(work_days, isodow(today)) AS off_day,
         timezone(zone, CAST(today + CAST(coalesce(list_min(list_filter(range(1, 8), d -> list_contains(work_days, isodow(today + CAST(d AS INTEGER))))), 1) AS INTEGER) AS TIMESTAMP)) AS next_work_start,
         least(greatest(coalesce(TRY_CAST(c->>'top_n' AS INTEGER), 3), 1), 5) AS top_n,
         least(greatest(coalesce(TRY_CAST(c->>'next_up_max' AS INTEGER), 7), 1), 12) AS next_up_max,
         greatest(coalesce(TRY_CAST(c->>'cleanup_after_days' AS INTEGER), 30), 1) AS cleanup_days,
          greatest(coalesce(TRY_CAST(c->>'stale_days' AS INTEGER), 14), 1) AS stale_days,
          -- The setup's judging rules (curation.criteria and curation.evidence).
          concat_ws('|', coalesce(c->>'criteria', ''), coalesce(CAST(c->'evidence' AS VARCHAR), '')) AS judging,
         (SELECT max(curated_at) FROM curations) AS curated_at
  FROM day
),
src AS (
  SELECT CAST(s->>'id' AS VARCHAR) AS id, CAST(s->>'icon' AS VARCHAR) AS icon
  FROM (SELECT unnest(from_json(sources, '["json"]')) AS s FROM setting)
),
open AS (
  -- A reminder whose time came is the person's move, whatever the source says by now.
  SELECT i.* REPLACE (CASE WHEN rm.item_id IS NOT NULL THEN 'needs_you' ELSE i.lane END AS lane),
         rm.item_id IS NOT NULL AS reminded,
         c.verdict, c.reason AS curated_reason, coalesce(rm.text, c.why) AS why, CASE WHEN rm.item_id IS NULL THEN c.next_step END AS next_step, c.rank AS curated_rank, c.top,
         c.priority AS curated_priority, CASE WHEN NOT g.lapsed THEN g.merge_into END AS merge_into, p.priority AS person_priority, p.place AS person_place,
         -- The curation deferred it to a time the item itself names (after a leave, a
         -- holiday); the person's own priority shows it again.
         CASE WHEN c.defer_until > now() AND p.priority IS NULL AND i.family IS DISTINCT FROM 'signal'
              THEN c.defer_until END AS deferred_until,
         c.item_id IS NOT NULL AS curated,
         -- Already tracked elsewhere: the person marked it (Tracked) or linked a journal entry,
         -- or the curation found it in a journal entry or todo. It shows under watch with
         -- where; the person's own priority, or a change of the item, brings it back.
         i.family IS DISTINCT FROM 'signal' AND p.priority IS NULL
           AND (tk.item_id IS NOT NULL OR i.journal_item_id IS NOT NULL OR c.tracked_in IS NOT NULL) AS tracked,
         CASE WHEN tk.item_id IS NOT NULL THEN nullif(tk.tracked_in, '')
              WHEN i.journal_item_id IS NOT NULL THEN NULL
              ELSE c.tracked_in END AS tracked_in,
         tk.item_id IS NULL AND i.journal_item_id IS NOT NULL AS tracked_in_journal,
         coalesce(m.cleanup, false) AS cleanup_status,
         date_diff('day', coalesce(i.last_activity_at, i.first_seen_at), now()) AS idle_days,
         -- When a signal started: the source's start time, else its last activity, else
          -- when the board first saw it. It escalated at attrs.escalated_at (the sweep sets
          -- it when the severity rises), or when a related signal (same group_key) did.
          CASE WHEN i.family = 'signal' THEN coalesce(TRY_CAST(json_extract_string(i.attrs, '$.started_at') AS TIMESTAMPTZ),
                                                      i.last_activity_at, i.source_updated_at, i.first_seen_at) END AS signal_since,
          CASE WHEN i.family = 'signal' THEN max(TRY_CAST(json_extract_string(i.attrs, '$.escalated_at') AS TIMESTAMPTZ))
                 OVER (PARTITION BY i.family, coalesce(i.group_key, i.id)) END AS escalated_at,
         CASE WHEN i.family = 'signal' THEN
           (s.promote_attr IS NULL AND len(s.promote_labels) = 0)
           OR coalesce(list_contains(s.promote_values, lower(json_extract_string(i.attrs, '$."' || s.promote_attr || '"'))), false)
           OR list_has_any(s.promote_labels, list_transform(coalesce(TRY_CAST(from_json(i.labels, '["varchar"]') AS VARCHAR[]), []), v -> lower(v)))
         END AS promotable,
          s.top_n, s.next_up_max, s.cleanup_days, s.stale_days, s.curated_at, s.owners, s.off_day, s.next_work_start,
          -- What the curation reads besides the item's sources: the judging rules, the
          -- person's snooze, the item's journal link and the person's Tracked. A
          -- judgement made on other evidence still shows, but is judged again
          -- (curate_input.curated is false).
          md5(concat_ws('|', s.judging, i.lane, coalesce(CAST(i.snoozed_until AS VARCHAR), ''), coalesce(i.journal_item_id, ''),
                        coalesce(tk.tracked_in, '-'))) AS evidence,
          -- A lapsed merge is judged again, so the item can merge into what took its place.
          CASE WHEN g.lapsed IS NOT TRUE THEN c.evidence END AS judged_evidence
   FROM board_items i
  JOIN setting s ON true
  LEFT JOIN curation c ON c.item_id = i.id AND c.fingerprint = i.fingerprint
  LEFT JOIN merges g ON g.item_id = c.item_id AND g.fingerprint = c.fingerprint
  LEFT JOIN prefs p ON p.item_id = i.id
  LEFT JOIN tracked tk ON tk.item_id = i.id AND tk.fingerprint = i.fingerprint
  LEFT JOIN lane_map m ON m.kind = i.kind AND m.status = i.status
  LEFT JOIN reminders rm ON rm.item_id = i.id AND rm."at" <= now()
  WHERE (i.lane <> 'done' OR rm.item_id IS NOT NULL)
    AND (i.person_state IS NULL OR (i.person_state = 'done' AND i.fingerprint IS DISTINCT FROM i.person_fingerprint))
    AND coalesce(i.snoozed_until <= now(), true)
),
signaled AS (
  -- The reason high_severity_signal promotes a signal: the curation's, or the
  -- escalation rule's (started at high severity in the last 24 hours, or it or a
  -- related signal got worse in the last 24 hours).
  SELECT o.*,
         o.family = 'signal' AND NOT coalesce(o.promotable AND (
           (o.verdict = 'actionable' AND o.curated_reason = 'high_severity_signal')
           OR (o.severity = 'high' AND o.signal_since > now() - INTERVAL 24 HOUR)
           OR o.escalated_at > now() - INTERVAL 24 HOUR), false) AS quiet_signal,
          -- Not the one item of its Journal item (an item the curation merged into
          -- another never is that one). Updates only compete with updates, so a story
          -- never hides the work linked to the same Journal item.
          coalesce(CASE WHEN o.journal_item_id IS NOT NULL
                           THEN row_number() OVER (PARTITION BY o.journal_item_id, o.family IS NOT DISTINCT FROM 'update'
                                                  ORDER BY o.merge_into IS NOT NULL,
                                                           (o.person_priority IS NOT NULL OR o.person_place IS NOT NULL OR o.plan_day IS NOT NULL) DESC,
                                                           coalesce(o.last_activity_at, o.source_updated_at, o.first_seen_at) DESC, o.id) END, 1) > 1 AS repeated
  FROM open o
),
judged AS (
  SELECT o.*,
         -- The person's priority keeps an item out of watch and cleanup: it stays in its lane.
         -- Waiting on a named other person stays someone else's move whatever the curation said.
         CASE WHEN o.lane = 'waiting' AND coalesce(o.waiting_on, '') <> '' AND NOT list_contains(o.owners, o.waiting_on)
                   AND o.verdict IS DISTINCT FROM 'noise' THEN 'waiting'
              WHEN o.curated AND o.verdict IN ('watch', 'cleanup', 'noise') AND o.person_priority IS NOT NULL THEN o.lane
              WHEN o.curated THEN CASE WHEN o.verdict = 'actionable' THEN 'needs_you' ELSE o.verdict END
              ELSE o.lane END AS judged_lane,
         CASE WHEN o.family = 'signal' THEN CASE WHEN NOT o.quiet_signal THEN 'high_severity_signal' END
              WHEN o.curated THEN CASE WHEN o.verdict = 'actionable' THEN o.curated_reason END
              WHEN o.lane = 'needs_you' THEN o.lane_reason END AS reason
  FROM signaled o
),
prioritized AS (
  -- What the item itself is worth, whatever bucket it lands in: the person's priority,
  -- else urgent for a signal that is the person's move, else the curation's; any
  -- other signal has none, not even the person's, so it never ranks above an ask.
  SELECT j.*,
         CASE WHEN NOT coalesce(j.quiet_signal, false) THEN
           coalesce(j.person_priority,
                    CASE WHEN j.family = 'signal' THEN 'urgent' END,
                    CASE WHEN j.verdict = 'actionable' THEN j.curated_priority END) END AS item_priority
  FROM judged j
),
placed AS (
  SELECT j.*,
         -- Updates are news, never work: only the Updates page shows them (views.sql).
         CASE WHEN j.family = 'update' THEN 'update'
              WHEN j.reminded THEN 'next'
              WHEN j.merge_into IS NOT NULL THEN 'hidden'
              WHEN j.repeated AND j.person_priority IS NULL AND j.person_place IS NULL THEN 'hidden'
              WHEN j.person_place IS NOT NULL THEN j.person_place
              WHEN j.deferred_until IS NOT NULL THEN 'deferred'
              -- What the person tracks elsewhere (never a signal) shows under watch, even
              -- when judged noise.
              WHEN j.tracked THEN 'watch'
              -- The person's own priority also brings back what the curation judged noise.
              WHEN j.verdict = 'noise' AND j.person_priority IS NULL THEN 'hidden'
              WHEN j.quiet_signal THEN 'signals'
              -- A status of old work (a long-forgotten request) is cleanup unless the person
              -- set its priority or it is due soon.
              WHEN j.cleanup_status AND j.person_priority IS NULL AND j.family IS DISTINCT FROM 'signal'
                   AND coalesce(j.due_at > now() + INTERVAL 2 DAY, true) THEN 'cleanup'
              -- A signal that is the person's move (high_severity_signal) competes for
              -- Today's top, whatever the curation judged short of noise.
              WHEN j.judged_lane IN ('needs_you', 'watch') AND j.family = 'signal' THEN 'top'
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
              WHEN j.judged_lane = 'needs_you' AND j.off_day AND j.item_priority IS DISTINCT FROM 'urgent'
                   AND coalesce(j.due_at >= j.next_work_start, true) THEN 'more'
              WHEN j.judged_lane = 'needs_you' AND j.curated AND j.top IS NOT NULL THEN 'top'
              WHEN j.judged_lane = 'needs_you' THEN 'next'
              WHEN j.judged_lane = 'waiting' THEN 'waiting'
              ELSE 'watch'
         END AS placed,
         j.reminded OR j.person_priority IS NOT NULL OR j.person_place IS NOT NULL OR j.plan_day IS NOT NULL
           OR CASE coalesce(ad.today, 'all')
                WHEN 'none' THEN false
                WHEN 'high_collapsed' THEN coalesce(j.severity = 'high' OR j.item_priority IN ('urgent', 'high'), false)
                ELSE true END AS on_today,
         coalesce(ad.today = 'high_collapsed', false) AS collapsed_area
  FROM prioritized j LEFT JOIN area_defs ad ON ad.id = j.area
),
ranked AS (
  SELECT p.*,
         row_number() OVER (
           ORDER BY coalesce(p.quiet_signal, false) AND p.person_place IS NULL,
                    p.person_place IS NULL,
                    p.plan_rank NULLS LAST,
                    list_position(['urgent', 'high', 'normal', 'low'], p.item_priority) NULLS LAST,
                    p.curated_rank NULLS LAST, p.top NULLS LAST,
                    r.weight DESC NULLS LAST,
                    p.due_at NULLS LAST,
                    p.family = 'signal',
                    p.last_activity_at DESC NULLS LAST, p.first_seen_at DESC, p.id) AS rank
  FROM placed p LEFT JOIN reasons r ON r.reason = p.reason
),
cut AS (
  SELECT r.*,
         -- What the person put there stays there; it ranks first, so it takes the slots.
         CASE WHEN NOT r.on_today AND r.placed IN ('top', 'next') THEN 'more'
              WHEN r.placed = 'top' AND r.person_place IS NULL AND row_number() OVER (PARTITION BY r.placed, r.on_today ORDER BY r.rank) > r.top_n
                   -- Signals of a high_collapsed area beyond the top wait in the area's one line.
                   THEN CASE WHEN r.collapsed_area AND r.family IS NOT DISTINCT FROM 'signal' AND r.person_priority IS NULL THEN 'signals' ELSE 'next' END
              ELSE r.placed END AS placed2
  FROM ranked r
),
bucketed AS (
  SELECT c.*,
         CASE WHEN c.placed2 = 'next' AND c.person_place IS DISTINCT FROM 'next' AND NOT c.reminded AND row_number() OVER (PARTITION BY c.placed2 ORDER BY c.rank) > c.next_up_max
              THEN 'more' ELSE c.placed2 END AS bucket
  FROM cut c
),
closed AS (
  SELECT l.key FROM log l WHERE l.kind = 'retired' AND l."at" > now() - INTERVAL 1 DAY GROUP BY l.key HAVING count(*) >= 2
),
offered AS (
  SELECT o.item_id, to_json(list(json_object('verb', o.verb, 'label', o.label, 'keys', o.keys) ORDER BY o.verb)) AS offers
  FROM (SELECT l.item_id, v.verb, any_value(v.label) AS label, to_json(list(DISTINCT l.source || ' ' || l.key ORDER BY l.source || ' ' || l.key)) AS keys
        FROM links l JOIN source_verbs v ON v.source = l.source
        LEFT JOIN lane_map m ON m.kind = l.kind AND m.status = l.state
        -- Only what is still open: a row can stand for an open and a closed object.
        WHERE m.lane IS DISTINCT FROM 'done' AND (json_array_length(v.kinds) = 0 OR list_contains(from_json(v.kinds, '["varchar"]'), l.kind))
        GROUP BY l.item_id, v.verb) o
  GROUP BY o.item_id
),
areal AS (
  SELECT b.*,
         ad.id IS NULL OR list_contains(from_json(ad.lanes, '["varchar"]'), b.lane) AS in_area,
         coalesce(len(ad.group_by) > 0, false) AS area_grouped,
         b.family IS NOT DISTINCT FROM 'signal' AND cl.key IS NOT NULL AS flapping,
         o.offers,
         -- The area's up to three sort keys as text that sorts like the value.
         list_transform([0, 1, 2], n -> CASE json_extract_string(ad.sort, '$[' || n || '].column')
           WHEN 'severity' THEN CAST(coalesce(list_position(['low', 'medium', 'high'], b.severity), 0) AS VARCHAR)
           WHEN 'priority' THEN CAST(coalesce(list_position(['low', 'normal', 'high', 'urgent'], b.item_priority), 0) AS VARCHAR)
           WHEN 'first_seen_at' THEN strftime(timezone('UTC', b.first_seen_at), '%Y%m%d%H%M%S')
           WHEN 'updated_at' THEN strftime(timezone('UTC', coalesce(b.source_updated_at, b.last_activity_at, b.updated_at)), '%Y%m%d%H%M%S')
           WHEN 'due_at' THEN strftime(timezone('UTC', b.due_at), '%Y%m%d%H%M%S')
           WHEN 'title' THEN lower(b.title) END) AS sort_keys,
         list_transform([0, 1, 2], n -> coalesce(json_extract_string(ad.sort, '$[' || n || '].dir') = 'desc', false)) AS sort_desc
  FROM bucketed b
  LEFT JOIN area_defs ad ON ad.id = b.area
  LEFT JOIN closed cl ON cl.key = b.id
  LEFT JOIN offered o ON o.item_id = b.id
)
SELECT b.* EXCLUDE (sort_keys, sort_desc),
       row_number() OVER (PARTITION BY b.area ORDER BY b.flapping,
         CASE WHEN b.sort_desc[1] THEN b.sort_keys[1] END DESC NULLS LAST, CASE WHEN NOT b.sort_desc[1] THEN b.sort_keys[1] END NULLS LAST,
         CASE WHEN b.sort_desc[2] THEN b.sort_keys[2] END DESC NULLS LAST, CASE WHEN NOT b.sort_desc[2] THEN b.sort_keys[2] END NULLS LAST,
         CASE WHEN b.sort_desc[3] THEN b.sort_keys[3] END DESC NULLS LAST, CASE WHEN NOT b.sort_desc[3] THEN b.sort_keys[3] END NULLS LAST,
         b.rank) AS area_rank,
       coalesce(b.item_priority,
                CASE WHEN b.bucket = 'top' THEN 'urgent'
                     WHEN b.bucket IN ('next', 'triage') THEN 'high'
                     WHEN b.bucket = 'more' OR (b.bucket = 'waiting' AND coalesce(b.waiting_on, '') <> '') THEN 'normal'
                     ELSE 'low' END) AS effective_priority,
       CASE WHEN b.family = 'signal' THEN greatest(date_diff('hour', b.signal_since, now()) // 24, 0) END AS firing_days,
       coalesce(m.icon, k.icon) AS status_icon, m.tint AS status_tint, src.icon AS source_icon,
       list_min(list_filter([
         b.deferred_until,
         b.due_at - INTERVAL 2 DAY,
         CASE WHEN b.severity = 'high' THEN b.signal_since + INTERVAL 24 HOUR END,
         b.escalated_at + INTERVAL 24 HOUR,
         -- firing_days counts hour boundaries (date_diff), so its next day starts at a
         -- whole hour. Idle days and working days change at day starts (focus_state).
         date_trunc('hour', b.signal_since) + (greatest(date_diff('hour', b.signal_since, now()) // 24, 0) + 1) * INTERVAL 24 HOUR
       ], t -> t > now())) AS bucket_until
FROM areal b
LEFT JOIN lane_map m ON m.kind = b.kind AND m.status = b.status
LEFT JOIN kind_defs k ON k.kind = b.kind
LEFT JOIN src ON src.id = b.source;

-- The stored focus every page reads; refresh.json rebuilds it in each write.
CREATE OR REPLACE TABLE w.focus_rows AS SELECT * FROM w.focus_live;
CREATE OR REPLACE VIEW w.board_focus AS SELECT * FROM focus_rows;

-- The open items the curate step judges, most in need first: new or changed since
-- their curation (the item or the evidence besides it), then the rest of the open
-- board, at most curation.budget rows. Computed live (it feeds a write batch, not a
-- page), so a snooze that ended since the last refresh is judged too.
CREATE OR REPLACE VIEW w.curate_input AS
SELECT f.id, f.title, f.kind, f.family, f.status, f.lane, f.lane_reason, f.owner, f.waiting_on, f.last_actor,
       f.last_comment, f.asks_me, f.escalated_at, f.due_at, f.severity, f.area, f.source, f.url, f.summary_md, f.first_seen_at, f.last_activity_at,
       f.idle_days, f.idle_days >= f.stale_days AS stale, f.curated AND f.judged_evidence IS NOT DISTINCT FROM f.evidence AS curated, f.verdict, f.curated_reason AS reason, f.why, f.next_step, f.bucket,
       f.journal_item_id, f.tracked, f.tracked_in
FROM focus_live f
ORDER BY f.curated AND f.judged_evidence IS NOT DISTINCT FROM f.evidence, f.rank
LIMIT (SELECT least(greatest(coalesce(TRY_CAST(TRY_CAST(max(value) AS JSON)->>'budget' AS INTEGER), 120), 10), 300) FROM meta WHERE key = 'curation');
