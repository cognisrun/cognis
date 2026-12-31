The conversations of these Work board items changed in sweep `{{ steps.plan.outputs.sweep_id }}`: {{ steps.merge.outputs.threads }}. The ledger is alias `w` = `{{ vars.ledger }}`.

Read them: `SELECT i.id, i.title, i.lane, k.key, k.url, k.title AS link_title, k.thread, k.summary_md FROM w.items i JOIN w.links k ON k.item_id = i.id WHERE i.id IN (<the ids>)`, plus the open items that might belong together: `SELECT id, title FROM w.items WHERE lane <> 'done' ORDER BY id LIMIT 200`. You may open the conversations with the sources' skills (`SELECT value FROM w.meta WHERE key = 'sources'`); read only, change nothing in any source.

Propose only what the conversations clearly show, and nothing when they show nothing new:
- `item.link` {item_id, link: {system, kind, key, url?, title?, role?}} when a conversation names an object of another source that belongs to the item (a record, a change, a thread) and the board does not hold it yet; `role` is one of origin, record, thread, message, signal, event, document, related;
- `promise.add` {item_id, direction mine|theirs, who, text, due_at?} when someone promised something with a clear owner: `mine` when the board's owner promised, `theirs` when someone promised the owner.

Write them with ONE `data_sql` call with `commit` and `rebase: true` (a quick sweep may commit to the ledger meanwhile), all with target `board` and group `sweep`:

```sql
INSERT INTO w.proposals (id, origin, created_at, state, summary) VALUES ('sweep:{{ steps.plan.outputs.sweep_id }}', 'sweep', now(), 'open', '<one line>');
INSERT INTO w.proposal_actions (proposal_id, n, "group", kind, target, title, params, item_id, mode, selected, result, reason)
SELECT 'sweep:{{ steps.plan.outputs.sweep_id }}', v.n, 'sweep', v.kind, 'board', v.title, CAST(v.params AS JSON), v.item_id,
       CASE WHEN coalesce(p.mode, 'never') = 'never' THEN 'ask' ELSE p.mode END,
       coalesce(p.mode, 'never') <> 'never',
       CASE WHEN coalesce(p.mode, 'never') = 'never' THEN 'failed' END,
       CASE WHEN coalesce(p.mode, 'never') = 'never' THEN coalesce(p.reason, 'unknown target') END
FROM (VALUES (1, '<item.link or promise.add>', '<title for the owner>', '<params JSON>', '<item id>'), ...) v(n, kind, title, params, item_id)
LEFT JOIN w.action_policy p ON p.kind = v.kind AND p.target = 'board';
```

Titles are one short line in the owner's language. If the guard refuses the batch, fix what it names and commit again. When it answers `conflict`, another save came first and nothing was written: send the same call again, up to 10 times, with a few seconds between. When there is nothing to propose, write nothing.
