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
| `detail` | `{columns?, notes_column?, history_column?, param?, sections?, page?}`: the detail sheet. `history_column` holds `[{at, actor?, text}]`. The note is editable when the `edit` slot maps an input to `notes_column`. `param` names a declared text param with `"transient": true` that holds the open item's key (its `row_key` value) while the detail or page shows. `sections` (up to 6, needs `param`) are plain data blocks (`markdown`, `key_value`, `metric`, `chart`, `timeline`, `data_table`; no `row_actions`, `item` or `when`) shown in the detail and evaluated with `param`, for example `"rows": {"query": "SELECT … WHERE item = $open"}`. `page` (needs `param`) is a declared page that shows the item in full: on a wide screen opening an item goes there with `param` set, its ‹ Back (or Vim's `h`) returns to the list with the same row focused; on a phone the detail opens full height with an **Open in full** button. When the list can start work, `r` opens the detail with the item's newest conversation docked in it. |
| `capture` | `{run, text_input, when_input?, kind_input?, placeholder?}`: quick capture above the list. An empty list with capture shows only the capture box unless the block declares `empty`. For one capture at the top of a page, put it on an untitled first items block whose rows are what the reader just added. |
| `holder_column`, `holder_kind_column`, `waiting_on_column` | Who has the item now (a person or an agent: `holder_kind` `person`, `agent` or other) and who it waits on. The row shows an owner chip `holder → waiting on`, with the waiting part only when it is someone else. Names are always written out. |
| `work.verbs[].request` | `true` on one conversation verb: the person writes in their own words what to do (required), and the agent gets the words unchanged. Shown last in the start sheet and in the row's menu. `actions` lists the document's actions the agent may use for changes in it. |
| `run` | `{id_column, result_column, cut_column?}`: the rows are finished agent work (what `on_finish` recorded). The detail shows the whole result from the work itself, else the recorded text, what was asked, and one button to its conversation or task. A tap anywhere on the row opens it, and `done` shows as a button with its `label` (Seen); `cut_column` is true where the recorded text was shortened. |
| `group` | `{column, header_columns?, collapsed?, summary_column?, page_column?, page_param?, page_value_column?, choose?, move?, layout?, lane_column?, start_after?}`: rows grouped by `column`, groups in the order their first row arrives (sort the query by the group first). Each group header shows its value, up to 3 `header_columns` of its first row and its count; the reader collapses a group (remembered on the device) and selects a whole group. `collapsed` starts groups collapsed. A group whose first row has the boolean `summary_column` true is only its header and count in static renderings (page, PDF, text); the live list still opens it. A block titled like one of its groups shows that name once, as the group header. `move` `{run, inputs?, value_input, targets?, when?}` lets the reader move rows to another group (lanes, states, areas): a drop or **Move to…** runs `run` with the group's value in `value_input` (text, or an enum offering every target). `targets` (`[{value, label}]`, up to 24) labels groups and adds ones no row has yet, such as an empty lane. `page_column` names, on the group's first row, the id of a document page that shows the group in full (an area's page); the header offers **Open in full** when the document has that page. `layout: "columns"` shows the groups side by side as a board (Kanban): the `move.targets` lead in their order and with their labels, empty ones included (an empty column still takes a drop), then any other group value in row order; each column is a header (label, count) over compact cards, about 18rem wide, and the board scrolls sideways (on a phone one column is about 85% of the width and snaps). `lane_column` (needs `layout: "columns"`) splits the rows into collapsible swimlanes by that column's value, each with every column. Static renderings (page, PDF, text) list each column as a headed section, lanes as outer headings. With `page_param` and `page_value_column` that page opens with the param set to the first row's value. `choose` `{run, inputs?, choice_input, options_column, when?}` puts buttons that act on the whole group in its header: `options_column` of the first row is a list of `{value, label, count?}` and a button runs `run` with its value in `choice_input`; `count` is how many rows it acts on, so the button can say when some are hidden. `start_after` names a board column to open scrolled past on a phone. |
| `order` | `{run, inputs?, rank_column, rank_input, when?}`: the reader moves rows by hand (drag the row, `⌥↑`/`⌥↓`, or **Move to…** in the row menu). `rank_column` is numeric and the query sorts by it; a move runs `run` with the new rank in `rank_input` (a non-integer `number` input): halfway between the new neighbours, one below the first, one above the last. Moves stay within a group. The row shows at its new place until the data reloads; a failed run puts it back. |
| `bulk` | Slots a selection can run: any of `done`, `snooze`, `plan`, `drop`, each also declared as a slot whose action has no `confirm` and no `chat` (a selection never skips a question). The reader selects rows (`x`, `⇧j`/`⇧k`, long press on touch, a group's **Select group**), and the floating bar runs the slot once per selected row, with one undo for all of them. Rows whose slot `when` does not match are skipped. |
| `receive` | `{run, inputs?, value_input?, value?, when?}`: the list takes rows moved from another item list of the same document. `inputs` map the moved row's columns, so the lists share their row shape; `value_input` with `value` adds this list's own value (its day, state or owner). The row leaves its list at once. A list with `receive` and `hide_when_empty` stays a destination while it is empty and hidden. |
| `limit` | Show the first N rows (1–100) with an inline **Zobrazit všech N** / **Show all N** that expands the list in place. Use it on overview pages; leave focused lists full. The count and the data are unchanged; only the rendering is shortened. |
| gesture slots | `done`, `snooze`, `plan`, `edit`, `decide`, `delegate`, `ask`, `open`, `drop`. Each `{run, label?, inputs?, when?, fixed?}`; `inputs` maps action inputs to row columns as in `row_actions`; `when` shows the gesture only on matching rows; `fixed` lists mapped text or number inputs a form sends unchanged without showing them, such as a version the action checks (the input mapped to `row_key` also is when it is a text or number input). |

`snooze` adds `until_input` (a `datetime` input of its action) and `presets`
(default all of `hour`, `evening`, `morning`, `next_week`, `pick`), with
`morning`/`evening` as `"HH:MM"` or `{"param": "..."}` naming a document param.
Times resolve in the document `timezone`; the menu shows each resolved time.
`plan` adds `day_input` (a `text` input that receives `YYYY-MM-DD`: today, or
the Monday of the current week for this week, in the document `timezone`; empty
for later), optional `preset_input` (text or enum, receives `today`,
`this_week` or `later`) and `presets` (default all three). `days` (0–14) also
offers that many days after today as drop targets and in Move to…; their
`day_input` is the date and `preset_input` receives `day`.
`delegate` adds optional `target_input` with `targets`
(`[{value, label, kind?}]`, `kind` `person` or `agent`, up to 12): the reader
hands the row to one of them, by dropping it on its chip or in Move to….
`decide` adds `choice_input` (text or enum) and `options_column` (a list of
options, recommended first); the row shows a square check and the options as
buttons.

A slot runs at once when the row (and the gesture) fills every input without a
default; otherwise, and always for `edit` and `ask`, it opens the action's form
prefilled from the row. Phones: swipe right = done, swipe left = snooze,
long-press or ⋯ = every gesture (long press selects instead when the list has
`bulk`; while rows are selected a tap toggles a row and nothing swipes).
Desktop: hover shows snooze/plan/edit/ask; keys on the focused list: `j`/`k`
move, `x` select, `⇧j`/`⇧k` extend the selection, `e` done, `s` snooze,
`t` today, `w` this week, `a` ask, `d` start work (or delegate), `r` reply
(the host opens the item with its conversation), `⌥↑`/`⌥↓` reorder,
Enter detail, `n` new, `z` undo, Esc clears the selection. With rows selected,
`e`, `s`, `t` and `w` act on the selection. Edit is in the row menu and the
detail. The key hint row shows once per
page, under the focused list or else under the first one. With reduced motion a swipe
opens the menu instead. Static exports show a plain list (a board as headed sections per column).

### Moving rows

Every destination a list declares (another group, a plan preset or day, an
owner, another list, a place in the order) is reachable three ways, each running
the same declared action, so its guards and authorization are the same: drag the
row (pointer: press and move; touch: long press, then move; a long press
without moving still opens the menu), **Move to…** in the row's ⋯ menu or the
detail, or `m` on the focused row. While a row is dragged its groups mark the
drop target, an insertion line shows its place in its own group, the page
scrolls near the edge, and a bar offers the targets the list does not show
(plan days, owners, other lists, empty lanes). Esc or a release outside every
target cancels. The row shows at its new place at once; `z` or the toast undoes
it when the action declares `undo`.

## Keyboard shortcuts

Every app answers to the reader's keymap profile, a user preference that holds
on all their devices (`standard` or `vim`; agents read and change it with the
`app_keymap` tool). Keys act only while focus is inside the document, never in
text fields, and never with ⌘/Ctrl. `?` opens the shortcut sheet: the app's own
shortcuts, then the profile's keys.

| Key | standard | vim adds |
|---|---|---|
| `j`/`k`, `↓`/`↑` | next / previous row | same |
| `Home`/`End` | first / last | also `gg` / `G` |
| `x`, `⇧j`/`⇧k` | select, extend the selection | same; `V` starts a range that grows as you move (`V` again ends it) |
| `Esc` | clear the selection | same |
| `e` `s` `t` `w` | done, snooze, today, this week | same |
| `a` `d` `r` | ask, start work (or delegate), reply | same |
| `⌥↑`/`⌥↓` | reorder | same |
| `m` | Move to… | same |
| `↵` | open the detail | also `l`; on a group header `l` opens the group |
| `h` | none | close the detail (back to the row it came from); on a row close its group, on a header close it |
| `n` `z` | new, undo | also `u` undo |
| `/` | none | focus the page's first filter or search |
| `?` | shortcut sheet | same |

Vim's keys take nothing from standard (`s` stays snooze), so no action moves.

An app adds its own keys with top-level `shortcuts` (at most 16):

```json
"shortcuts": [
  {"key": "b", "label": "Drop", "slot": "drop"},
  {"key": "p", "label": "Later", "page": "later"},
  {"key": "1", "label": "Done ones", "param": "view", "value": "done"},
  {"key": "e", "label": "Archive", "run": "archive", "override": true}
]
```

Each has one printable `key`, a `label` and exactly one target: `run` (a
declared action: its control on the shown page gets focus, or runs when it has
no fields), `slot` (an item slot an item list declares; acts on the focused row
or the selection), `page`, or `param` with `value` (one of its options for an
enum). Publishing rejects unknown targets, duplicate keys, modifier
combinations, `Enter`, `Esc`, `Tab`, `Space`, `?`, and any standard or Vim key
without `"override": true`. The Cognis app's own shortcuts (⌘K Spotlight,
⌘⇧K quick composer, ⌘F find, Ctrl+Tab and Ctrl+` window switcher, and their Ctrl forms) are never
available, not even with `override`. Declared shortcuts show in the hint row and the
sheet, and the ones that are not item slots are listed in ⌘K while the app is
open.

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

## Proposal

A `proposal` lists actions an agent suggests; the reader keeps or drops each with
a toggle and confirms them with one **Apply N** button.

```json
{"type": "proposal", "title": "Proposed actions",
 "rows": {"query": "SELECT * FROM proposal_actions WHERE proposal_id = (SELECT max(id) FROM proposals WHERE state = 'open') ORDER BY n"},
 "apply": "apply_proposal", "dismiss": "dismiss_proposal"}
```

Row columns: `n` (unique number), `title`, optional `group` (rows group under
it), `meta` (one line under the title), `mode` (`auto` shows "runs now", `ask`
"after your OK"), `selected` (initial toggle, default true), `result`
(`pending`, `done`, `failed`, `waiting`) with `reason`, and the required
`proposal_id` (the same on every row). Other columns are ignored. A row with a result other
than `pending` shows it instead of its toggle.

`apply` names an action whose inputs are exactly `proposal_id` (text) and
`selected` (enum, `multiple: true`, options the selectable `n` values as
numbers, e.g. an options query); it runs once per confirmation with the toggled-on numbers. The
optional `dismiss` action takes only `proposal_id`. The block knows nothing
about what the actions do: the apply workflow writes each row's `result`, and
the next data load shows it.

## Work list

`{"type": "work_list", "title": "Agents now", "limit": 5}` shows the document
owner the live work this document or its app started (waiting for you, running,
queued, done today, failed), each as a work card with its inline answers.
`limit` caps each state group. `filter` keeps one `agent`'s work, only work
started on a row of an item list (`items: true`, so no schedule or button runs)
or only some groups (`states`: waiting, running, queued, done, failed).
`filter_columns` `{title?, agent?, verb?, key?}` names the page's filter columns these
facts stand for, so the page's `item_filter` narrows the block too. Other readers and exports do not see it.

## Filters and search

`item_filter` at the top of a page narrows its item lists in the browser, without a query:

```json
{"type": "item_filter", "id": "filters", "search_columns": ["title", "note", "labels"],
 "facets": [{"column": "area", "label": "Area"},
            {"column": "owner", "label": "Owner", "values": [{"value": "me", "label": "You"}]},
            {"column": "source", "label": "Source", "image_column": "source_icon"}]}
```

Facet and search columns are declared columns of the lists; a list cell (`["bug", "p1"]`) counts for
each entry. `values` gives labels and order. A facet shows only while the page has more than one value
for it. The reader's choices are kept per block on the device, so give the block an `id`. `/` focuses the
search. `lists` limits the bar to some lists by block id. It searches only rows the lists loaded: use a
query param and a `search` block when the list has a `LIMIT` below its size. A list with an `id` also
offers its rows in Spotlight (⌘K) while its page is open. Copies only say that filters work live.

The bar is one row: search, quick filters, and a Filter button with every facet. `quick_column` (the
column of a facet) shows its five values with the most rows as one-tap chips. For the reader's own
quick filters give `saved` a query of rows `id`, `name`, `filter` (JSON `{"facets": {"area": ["Code"]},
"search": "", "params": {}}`) and the actions that write them: `"save": {"run": "save_filter", "inputs":
{"id": "id", "name": "name", "filter": "filter", "page": "page"}}`, `"remove": {"run": "remove_filter",
"inputs": {"id": "id"}}` (all text inputs; saving an existing `id` renames it).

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
