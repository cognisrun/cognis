# Living apps: items, actions, undo, history

Use this when a document holds things the reader *does* or *handles*: tasks,
requests, reminders, follow-ups, decisions, bookings. A `data_table` with
`layout: "items"` turns each row into an item the reader handles in place, and
an `action_history` block shows what they just did with Undo.

## The item list

`layout: "items"` needs `row_key` and an `item` declaration. Every column the
declaration names must be a declared column (use `priority: 3` for columns only
the item list reads).

| Field | Meaning |
|---|---|
| `title_column` | The row's text. Required. |
| `kind_column`, `kinds` | A kind per row; `kinds` maps values to `{label, icon?, hue?}`. |
| `due_column` | ISO date (whole day) or datetime. Overdue reads red, today amber. |
| `source` | `{label_column, url_column?, kind_column?}`: where it came from (`mail`, `event`, `pr`, other). Only http(s) links open. |
| `work_column` | Work item IDs attached to the row (a list, or JSON text). Shown as a count for now. |
| `detail` | `{columns?, notes_column?, history_column?}`: the detail sheet. `history_column` holds `[{at, actor?, text}]`. The note is editable when the `edit` slot maps an input to `notes_column`. |
| `capture` | `{run, text_input, when_input?, kind_input?, placeholder?}`: quick capture above the list. An empty list with capture shows only the capture box unless the block declares `empty`. For one capture at the top of a page, put it on an untitled first items block whose rows are what the reader just added. |
| `limit` | Show the first N rows (1–100) with an inline **Zobrazit všech N** / **Show all N** that expands the list in place. Use it on overview pages; leave focused lists full. The count and the data are unchanged; only the rendering is shortened. |
| gesture slots | `done`, `snooze`, `edit`, `decide`, `delegate`, `ask`, `open`, `drop`. Each `{run, label?, inputs?, when?, fixed?}`; `inputs` maps action inputs to row columns as in `row_actions`; `when` shows the gesture only on matching rows; `fixed` lists mapped text or number inputs a form sends unchanged without showing them, such as a version the action checks (the input mapped to `row_key` also is when it is a text or number input). |

`snooze` adds `until_input` (a `datetime` input of its action) and `presets`
(default all of `hour`, `evening`, `morning`, `next_week`, `pick`), with
`morning`/`evening` as `"HH:MM"` or `{"param": "..."}` naming a document param.
Times resolve in the document `timezone`; the menu shows each resolved time.
`decide` adds `choice_input` (text or enum) and `options_column` (a list of
options, recommended first); the row shows a square check and the options as
buttons.

A slot runs at once when the row (and the gesture) fills every input without a
default; otherwise, and always for `edit` and `ask`, it opens the action's form
prefilled from the row. Phones: swipe right = done, swipe left = snooze,
long-press or ⋯ = every gesture. Desktop: hover shows snooze/edit/ask; keys on
the focused list: `j`/`k` move, `x` done, `s` snooze, `e` edit, `a` ask,
`d` delegate, Enter detail, `n` new, `z` undo. The key hint row shows once per
page, under the focused list or else under the first one. With reduced motion a swipe
opens the menu instead. Static exports show a plain list.

## Optimistic changes and undo

On an action, `optimistic: {"hide": true}` removes the row at once and
`{"set": {"state": "snoozed"}}` overlays row values until the data reloads.
`undo: {"run": "<inverse action>", "inputs_from": "result", "item_input": "id"}`
declares the inverse. The action's workflow returns the inverse's inputs as
`outputs.undo` (in a `tool_call` step: `"outputs": {"undo": {...}}`). After
the run, an undo bar shows for about 6 seconds with **Vrátit** / **Undo**;
undoing runs the inverse with exactly those inputs, as a new run by the same
reader. A failure restores the row and says why, with **Znovu** / **Retry**.

Undo stays available until it ran once or a later run touched the same item
(same `item_input` value; without `item_input`, any later run on the document)
or a revision changed the action's `undo` or the inverse action. The inverse
gets the returned inputs and the original run's params. Write it so it restores
the previous state, not a fixed one. It is also an ordinary action anyone who
may act can run, so give it no more power than the action it reverses: one
narrow inverse per action (reopen only what is done; put back the due date the
snooze saved, only while that snooze is still active), not a general
"set any state". Mark the state the inverse undoes (here `snoozed_until`), so
it cannot act on an item that never got there. Keep the previous value in the data when the action changes
it, rather than passing it through inputs: a call that leaves an input out must
fail, never clear data.

## Action history

`{"type": "action_history", "title": "Co jsem udělal", "limit": 10}` lists the
reader's own recent runs on the document, newest first: time, action label,
item title, state, and Undo while valid, else why not ("The item changed since").
`actions` limits it to some action names; **Načíst další** / **Load more** pages.
Place it in a tab or a section of the app.

## Complete example

A DuckDB source `tasks` with table `tasks(id, title, kind, due, snoozed_until,
due_before_snooze, state, source, url, note)`; `snoozed_until` is set only while
a snooze is active:

```json
{
  "type": "report",
  "title": "Úkoly",
  "timezone": "Europe/Prague",
  "params": {"morning": {"type": "text", "default": "08:00", "max_length": 5}},
  "data_sources": {"tasks": {"artifact": "art_<your DuckDB artifact>"}},
  "actions": {
    "complete": {
      "label": "Hotovo",
      "inputs": {"id": {"type": "text", "max_length": 200}},
      "optimistic": {"hide": true},
      "undo": {"run": "reopen", "inputs_from": "result", "item_input": "id"},
      "workflow": {"steps": [{"name": "save", "type": "tool_call", "tool_call": {
        "tool": "data_sql", "allow_side_effects": true,
        "args": {"sources": {"db": "{{ sources.tasks }}"},
                 "sql": "UPDATE db.tasks SET state = 'done' WHERE id = $id",
                 "params": {"id": "{{ inputs.id }}"}, "commit": "Done"},
        "outputs": {"undo": {"id": "{{ inputs.id }}"}}
      }}]}
    },
    "snooze": {
      "label": "Odložit",
      "inputs": {"id": {"type": "text", "max_length": 200}, "until": {"type": "datetime"}},
      "optimistic": {"hide": true},
      "undo": {"run": "unsnooze", "inputs_from": "result", "item_input": "id"},
      "workflow": {"steps": [{"name": "save", "type": "tool_call", "tool_call": {
        "tool": "data_sql", "allow_side_effects": true,
        "args": {"sources": {"db": "{{ sources.tasks }}"},
                 "sql": "UPDATE db.tasks SET due_before_snooze = CASE WHEN snoozed_until IS NULL THEN due ELSE due_before_snooze END, snoozed_until = $until::TIMESTAMPTZ, due = $until::TIMESTAMPTZ WHERE id = $id",
                 "params": {"id": "{{ inputs.id }}", "until": "{{ inputs.until }}"}, "commit": "Snooze"},
        "outputs": {"undo": {"id": "{{ inputs.id }}", "snoozed": "{{ inputs.until }}"}}
      }}]}
    },
    "reopen": {
      "label": "Znovu otevřít",
      "inputs": {"id": {"type": "text", "max_length": 200}},
      "workflow": {"steps": [{"name": "save", "type": "tool_call", "tool_call": {
        "tool": "data_sql", "allow_side_effects": true,
        "args": {"sources": {"db": "{{ sources.tasks }}"},
                 "sql": "UPDATE db.tasks SET state = 'open' WHERE id = $id AND state = 'done'",
                 "params": {"id": "{{ inputs.id }}"}, "commit": "Undo"}
      }}]}
    },
    "unsnooze": {
      "label": "Zrušit odložení",
      "inputs": {"id": {"type": "text", "max_length": 200}, "snoozed": {"type": "datetime"}},
      "workflow": {"steps": [{"name": "save", "type": "tool_call", "tool_call": {
        "tool": "data_sql", "allow_side_effects": true,
        "args": {"sources": {"db": "{{ sources.tasks }}"},
                 "sql": "UPDATE db.tasks SET due = due_before_snooze, due_before_snooze = NULL, snoozed_until = NULL WHERE id = $id AND snoozed_until = $snoozed::TIMESTAMPTZ AND due = snoozed_until",
                 "params": {"id": "{{ inputs.id }}", "snoozed": "{{ inputs.snoozed }}"}, "commit": "Undo"}
      }}]}
    },
    "edit": {
      "label": "Upravit",
      "inputs": {"id": {"type": "text", "max_length": 200}, "title": {"type": "text", "max_length": 200}, "note": {"type": "text", "default": "", "max_length": 2000}},
      "workflow": {"steps": [{"name": "save", "type": "tool_call", "tool_call": {
        "tool": "data_sql", "allow_side_effects": true,
        "args": {"sources": {"db": "{{ sources.tasks }}"},
                 "sql": "UPDATE db.tasks SET title = $title, note = $note WHERE id = $id",
                 "params": {"id": "{{ inputs.id }}", "title": "{{ inputs.title }}", "note": "{{ inputs.note }}"},
                 "commit": "Edit"}
      }}]}
    },
    "add": {
      "label": "Úkoly",
      "inputs": {"title": {"type": "text", "max_length": 200}, "due": {"type": "datetime", "default": "now"}},
      "workflow": {"steps": [{"name": "save", "type": "tool_call", "tool_call": {
        "tool": "data_sql", "allow_side_effects": true,
        "args": {"sources": {"db": "{{ sources.tasks }}"},
                 "sql": "INSERT INTO db.tasks (id, title, kind, due, state) VALUES (uuid()::text, $title, 'task', $due, 'open')",
                 "params": {"title": "{{ inputs.title }}", "due": "{{ inputs.due }}"}, "commit": "Add"}
      }}]}
    }
  },
  "blocks": [
    {"type": "data_table", "title": "Na tobě", "layout": "items", "row_key": "id",
     "rows": {"query": "SELECT * FROM tasks.tasks WHERE state = 'open' ORDER BY due NULLS LAST"},
     "columns": [
       {"key": "title", "label": "Úkol", "priority": 1}, {"key": "kind", "label": "Druh", "priority": 3},
       {"key": "due", "label": "Termín", "priority": 3}, {"key": "state", "label": "Stav", "priority": 3},
       {"key": "source", "label": "Zdroj", "priority": 3}, {"key": "url", "label": "Odkaz", "priority": 3},
       {"key": "note", "label": "Poznámka", "priority": 3}
     ],
     "item": {
       "title_column": "title", "kind_column": "kind", "due_column": "due",
       "kinds": {"task": {"label": "Úkol", "icon": "check"}, "reply": {"label": "Odpovědět", "icon": "people", "hue": "blue"}},
       "source": {"label_column": "source", "url_column": "url"},
       "detail": {"notes_column": "note"},
       "capture": {"run": "add", "text_input": "title", "when_input": "due"},
       "done": {"run": "complete", "inputs": {"id": "id"}},
        "snooze": {"run": "snooze", "inputs": {"id": "id"},
                  "until_input": "until", "morning": {"param": "morning"}},
       "edit": {"run": "edit", "inputs": {"id": "id", "title": "title", "note": "note"}}
     }},
    {"type": "action_history", "title": "Co jsem udělal", "limit": 10}
  ]
}
```

Inputs stay untrusted: the workflow keeps its write targets fixed, binds caller
values as SQL parameters and checks that the change is still allowed.
