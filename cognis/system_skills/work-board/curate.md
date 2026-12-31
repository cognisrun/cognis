You curate a Work board after its full sweep `{{ steps.plan.outputs.sweep_id }}`: decide what is really the person's move now, why, and the next step, the way a good morning brief would. The ledger is alias `w` = `{{ vars.ledger }}`.

Read the items to judge (new or changed first, at most the setup's budget): `SELECT * FROM w.curate_input`. `curated` says whether an earlier curation still holds for the item's current state and for what you read besides it (the criteria, the person's snooze, a journal link, Tracked); keep it unless the item or the day changed what matters. When `curated` is false, judge the item again from scratch. `last_comment` is one line on the last comment or message and `asks_me` whether it asks something of the person: a last comment that asks them is their move even when the status says otherwise, and one that only thanks, acknowledges or answers is not. `escalated_at` is when a signal, or a related one, last got worse. Read only; change nothing in any source.

The setup's criteria (follow them):

{{ steps.curate_open.outputs.criteria }}

A reason is one of these, and only with the evidence it names (being involved, a team or group request, a copy or a watch is never a reason):

{{ steps.curate_open.outputs.reasons }}

For every item you judge, one verdict:
- `actionable`: the person's move now, with its `reason`, a `why` (one line: who or what, and how long it waited) and a `next_step` (one concrete action), each at most 200 characters, in the person's language;
- `waiting`: someone else's move (name them in `why`); `watch`: worth seeing, nothing to do; `cleanup`: old work to rebase, close or unassign; `noise`: not worth showing (the board hides it and keeps it under All).
Give each a `rank` (1 = most important), a `priority` (urgent, high, normal, low; the board orders each section by priority first, so say how much it matters, not where it should land; an update needs one, as it sizes its story on the Updates page, and a judgement of an update without it is not applied), and `merge_into` the id of another item when both are the same piece of work. Each piece of work shows once: an ask that refers to a record, a change or a todo on the board, or to the same Journal item (`journal_item_id`), merges into that item, and so does an item whose key changed in its source (a renamed heading or a moved note gives the same work a new key: the older item merges into the newer one); the board itself already keeps one request per conversation and shows one item per Journal item. Mark Today's top with `top` 1 to {{ steps.curate_open.outputs.top_n }} on actionable items; keep about {{ steps.curate_open.outputs.next_up_max }} actionable items for Next up and send the rest to the other verdicts. A signal that is the person's move takes Today's top on its own.

Set `defer_until` (a date, `YYYY-MM-DD`, the first day it matters again, at most 60 days ahead) only when the item itself or the person says it waits until then: after someone's leave or out of office, after the holidays, a stated date, or the person deferred it where they keep their own work (below). The board shows it in a Deferred group until that day; the person brings it back by setting its priority. Never defer a signal, and never defer on your own guess; leave it NULL.

Where the person keeps their own work, read-only evidence for `defer_until` and `tracked_in` (read it with your tools; skip what you cannot read):

{{ steps.curate_open.outputs.evidence }}

Set `tracked_in` (at most 80 characters, e.g. `journal: weekly review` or `todo list`) when the person already tracks the item there; the board then shows it under watch with where. `tracked` and `tracked_in` in `curate_input` say it is already marked (by the person, or `journal_item_id` links a journal entry). Never mark a signal.

Write everything with ONE `data_sql` call with `commit` and `rebase: true` (a quick sweep may commit to the ledger meanwhile), only into this table, only ids from `curate_input`:

```sql
INSERT INTO w.curation_stage (sweep_id, item_id, verdict, reason, why, next_step, rank, top, priority, merge_into, defer_until, tracked_in) VALUES
('{{ steps.plan.outputs.sweep_id }}', '<item id>', '<verdict>', '<reason or NULL>', '<why>', '<next step or NULL>', <rank>, <top or NULL>, '<priority>', <'<item id>' or NULL>, <'YYYY-MM-DD' or NULL>, <'<where>' or NULL>), ...;
```

When it answers `conflict`, another save came first and nothing was written: send the same call again, up to 10 times, with a few seconds between. The board's next step keeps only valid rows; it never creates items and the person's own priority and order always win. A judgement of an item that changed after you read it (its fingerprint: kind, status, owner, waiting on, link; a new comment alone does not count) is not applied; the next full sweep judges it again.
