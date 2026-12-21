-- v_attention: the one definition of what needs the user, for the Journal and
-- every app that reads it (My Day). One row per open item that is on the user
-- or that the user waits for. A snoozed item is neither until it wakes, so it
-- has no row (the Journal lists it under Snoozed):
--   on_you:    the user owns an actionable item (Journal's "Waiting on you")
--   waiting:   the user waits for someone else
--   overdue:   on_you, not snoozed, and its time has passed; an item due at
--              local midnight is a whole-day due and is overdue the next day
--   due_today: on_you, not snoozed, not overdue, due later today
-- due is when the item is due: a deadline's due_at, a reminder's next_at,
-- otherwise due_at, else next_at. due_day is that day in the journal's timezone.
CREATE OR REPLACE VIEW j.v_attention AS
WITH
zone AS (SELECT coalesce(max(value) FILTER (WHERE key = 'timezone'), 'UTC') AS tz FROM meta),
open_items AS (
  SELECT
    i.id, i.title, i.kind, i.owner, i.created_at,
    CASE WHEN i.owner LIKE 'ext:%' THEN substr(i.owner, 5) END AS who,
    CASE i.kind WHEN 'deadline' THEN i.due_at WHEN 'reminder' THEN coalesce(i.next_at, i.due_at)
      ELSE coalesce(i.due_at, i.next_at) END AS due,
    i.state = 'snoozed' AND coalesce(i.next_at > now(), false) AS snoozed,
    i.owner LIKE 'user:%'
      AND i.kind IN ('commitment', 'decision', 'deadline', 'reminder', 'prep', 'work', 'handoff') AS on_you,
    i.kind = 'waiting_for' AND i.owner LIKE 'ext:%' AS waiting,
    z.tz
  FROM items i CROSS JOIN zone z
  WHERE i.state NOT IN ('done', 'dropped')
),
dated AS (
  SELECT *,
    CAST(timezone(tz, due) AS DATE) AS due_day,
    CAST(timezone(tz, due) AS TIME) = TIME '00:00' AS whole_day,
    CAST(timezone(tz, now()) AS DATE) AS today
  FROM open_items
  WHERE NOT snoozed AND (on_you OR waiting)
)
SELECT
  id, title, kind, owner, who, created_at, due, due_day, snoozed, on_you, waiting,
  coalesce(on_you AND NOT snoozed AND CASE WHEN whole_day THEN due_day < today ELSE due < now() END, false) AS overdue,
  coalesce(on_you AND NOT snoozed AND due_day = today AND (whole_day OR due >= now()), false) AS due_today
FROM dated;
