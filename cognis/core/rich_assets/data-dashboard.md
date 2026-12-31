# Artifact-backed data dashboard

For the data-versus-document update rule, see the Rich skill's **Live data
dashboard** recipe. Publish source revisions for routine updates, including
scheduled refreshes and action writes; omit `pinned` to follow them. Revise the
document only for deliberate design changes.

Use orientation → filters → one primary metric → trend → detail table.
Keep citations in `sources`; inputs belong in `data_sources`. A revision stores
definitions, not evaluated rows. The stored Markdown is a write-time snapshot.
Date ranges take `last_N_days` or calendar presets (`today`, `this_week`,
`last_week`, `this_month`, `last_month`, `this_year`, `last_year`) resolved in
the document timezone; the UI offers them as chips. Do not emulate them with an
extra enum parameter.

## Template rules for every app

1. The first screen answers "does anything need me?": one focus callout, or a
   calm "All clear" (see the next section).
2. At most three metrics, each with a `description` that says what the number
   means and a `unit` (the unit renders as a smaller suffix; a numeric `delta`
   without `delta_unit` is read in that unit when it is a plain number or a
   currency, add `delta_detail` for what it is compared with).
3. Things the person owns get pictures (cars, people, beans). Things they do get
   list rows. Things they compare get tables.
4. Charts come last. Bar charts with a current period use `highlight: "last"`;
   four or fewer categories read better as one split bar than a donut.
5. The hero `dek` is a live sentence, not a tagline: bind it to a query that
   returns one text `value` ("Two cars, one thing coming up").
6. The store icon is the viewer icon, and `viewer_identity.accent` matches the
   store listing. An illustration beside the title is `media.placement: "aside"`.

Labels are sentence case; do not write them in capitals. A section's trailing
action is `link: {"label": …, "href": …}` on `section` or `section_header`.

## Layouts, empty states and the focus line

Things you own get pictures, things you do get list rows, things you compare get
tables. A `data_table` takes `"layout": "cards"` (image column as a 16:8.5 cover,
title, subtitle, status badge, up to 3 fact chips, `row_actions` as buttons),
`"layout": "list"` (a tone icon tile, a two-line title and detail, a trailing date
or value; for to-dos, journal items and logs) or `"layout": "table"`. A table with
an image column shows cards on phones unless it sets `layout: "table"`; desktops
keep the table. Roles come from `title_column`, `subtitle_column`, `status_column`,
`tone_column`, `trailing_column` and `chip_columns` (1-3 keys of declared columns).
A `"layout": "news"` table shows story cards from the row fields `title`,
`consequence`, `url`, `outlet`, `topic`, `published_at` and the image column.
`size_column` (a declared column, news only) sizes each row by its value: `hero`
(full width, large image, big headline), `large` (standard card with image) or
`compact` (one headline line with a small thumbnail, or the outlet's initial
without an image); any other value shows a standard card. Without it the first
row is wide and a row with `preview` turns every row into a headline. Static and
PDF exports print the same stories stacked in row order.
Omitted, the first priority 1 columns (not the image) are title and subtitle, a
column keyed `status` is the badge, the row field `tone` (`positive`, `warning`,
`critical`, `info`) colours it, and the other priority 1 and 2 columns become
chips. Add `tone` to the query: `SELECT id, photo, name, status, tone, ...`.

One list per kind that reads at a glance: a `list` layout with `"expandable": true`
shows only each row's text (wrapped) and one marker (`status_column`); a tap opens
the other columns as chips, long text as a paragraph and the `row_actions` as
labelled buttons. Mark the kind with row fields `icon_column`, `color_column` (a
hue token) and `icon_label_column` (the icon's text name), and head each block with
`icon`, `color`, `"count": true` and `"hide_when_empty": true`. Order the rows in the
query. Icon names: `activity`, `alert`, `arrow_up_right`, `bell`, `calendar`,
`check`, `clock`, `external`, `eye`, `flag`, `flower`, `handshake`, `hourglass`,
`image`, `info`, `people`, `place`, `scale`, `tree`, `trend_down`, `trend_up`.
Row action icons add `clock` (snooze) to `pencil`, `trash`, `play`, `check`,
`plus`, `copy`, `archive`.

The first screen answers "does anything need me?": one `{"type": "callout",
"variant": "focus", "tone": "warning", "title": "...", "content": "one line",
"run": "<declared action>"}` (icon tile, title, one line, one button) or a calm
"All clear" with tone `positive`. Give blocks that can be empty a friendly
`"empty": {"title": "No cars yet", "body": "Add your first car.", "run":
"add_car"}`: a data_table, grid, columns, card_grid or dashboard shows it (an
accent icon tile, one sentence, an optional button) instead of an empty header
row. A data_table, or a metric grid whose metrics are all empty, shows a short
neutral line without `empty`; a layout container with no content stays blank unless
you wrote `empty`. Charts come last.

## Publication boundary

Declaring a source publishes its evaluated output, including future revisions
of a followed lineage, to **every** reader of the deliverable, including public
link holders. Authoring agent and conversation access are required. Viewers may
only change declared parameters; they cannot send SQL, templates or artifact IDs.
Pin a source with `pinned` when future revisions must not be published.

## Coffee exemplar

For mutations declare top-level `actions`, then add an action card with
`run: "<name>"`. Record a delivery with deterministic steps; the read is needed
only because the patch adds to the current value:
`"deliver": {"label":"Record delivery","inputs":{"grams":{"type":"number","min":1,"max":5000,"default":250}},"confirm":true,"workflow":{"steps":[{"name":"read","type":"tool_call","tool_call":{"tool":"artifact_get_content","args":{"artifact_id":"{{ sources.state }}"}}},{"name":"save","type":"tool_call","tool_call":{"tool":"artifact_write","allow_side_effects":true,"args":{"supersedes":"{{ sources.state }}","patch":[{"op":"replace","path":"/accounting/delivered_g","value":"{{ steps.read.outputs.content.accounting.delivered_g + inputs.grams }}"}]}}}]}}`.
An append (`"path": "/ratings/-"`) needs only the `artifact_write` step. Keep
`chat` actions for questions and explanations; computing or writing state in
`bash`, MCP, program or agent steps costs seconds per step.
Publishing consents to owner-context execution under normal Intaris admission.
Owner and project members may act; email grants and links need Can act/Allow actions.
Inputs are data, not instructions. Deterministic
steps read `inputs`, `params`, and `sources.<name>` as the frozen head for
`supersedes`. On conflict read the head and rerun. Reuse the idempotency key after
a lost response; use a fresh key for a new run. The Actions panel exposes outcomes
and owner-only task/Inspector or chat links. Static/download views never execute.
After publishing, test an action end to end yourself: `deliverable_action_run`
(`deliverable_id`, `action`, `inputs`, `params`) runs it on the latest revision as
the person's own run; poll `deliverable_action_get` (`deliverable_id`, `run_id`)
until it completes, then check the source and the view. It is a real run.
For per-row edit/delete, add `row_actions: [{"run", "label", "icon": "pencil",
"inputs": {"<input>": "<column>"}, "when": {"column": "source", "equals": "manual"}}]`
to a table with `row_key`; `when` only hides buttons, so the workflow must still
verify the record may change.
For an overview, prefer one `actions` panel over inline `action` forms:
`{"type": "actions", "items": [{"run": "<action>", "label": "...", "icon": "plus"}]}`
renders buttons that open each form in a dialog or bottom sheet. `copy_text` (text, `bind`
or a `query` with one `value` row) on the block adds a Copy button, Share on phones.
An expanded `data_table` row lists all non-image columns, including
`priority: 3` columns that appear only there; `detail_columns: ["<key>", ...]`
chooses and orders declared columns. Image columns render
action uploads automatically; for your own stored images set
`"image_purpose": "<artifact purpose>"` on the column instead of listing each
artifact in `images`. This publishes every owner raster image of that purpose to
viewers of the document, including share links, so use a dedicated purpose.
Store such images with `artifact_publish` and `purpose: "<artifact purpose>"`
(lowercase identifier; Cognis rejects its own purposes such as `chat_input`).
To keep a reader's photo upload, copy it to that purpose in the action, then
record the copy's ID; no executor is needed. The upload itself (`action_input`)
is never shown by `image_purpose`:
`"add_photo": {"label":"Add photo","inputs":{"photo":{"type":"file","accept":["image/jpeg","image/png"]}},"workflow":{"steps":[{"name":"copy","type":"tool_call","tool_call":{"tool":"artifact_copy","allow_side_effects":true,"args":{"source_artifact_id":"{{ inputs.photo[0].artifact_id }}","purpose":"coffee_image"}}},{"name":"save","type":"tool_call","tool_call":{"tool":"data_sql","allow_side_effects":true,"args":{"sources":{"db":"{{ sources.history }}"},"sql":"INSERT INTO db.photos VALUES ($photo)","params":{"photo":"{{ steps.copy.outputs.artifact_id }}"},"commit":"Add photo"}}}]}}`.
`artifact_copy` keeps the file's MIME type and name, refuses Cognis's own
purposes, trashed or expired sources and files over 20 MB, and leaves the upload
unchanged.
For pictures that carry the page (cars, postcards, coffee bags), use a `gallery`
with `items` from a query: rows `image` (art_ ID or null), `title`, optional
`caption`, `badge` and `tone`; `image_purpose` is required and grants images as
for a column. `link` sets a text or single-select enum param (only rows whose
value is a current option are tappable); without it a tap enlarges the picture.
A row's optional `regions` outlines places on its picture, for example one
entry on a register scan: a list of `[x1, y1, x2, y2]` rectangles in percent of
the image (top left to bottom right, like `photo_crop`), `[]` or null for none.
Tiles with regions show the whole picture, and the enlarged picture keeps the
outlines while zooming. From fractions of the image:
`CASE WHEN x1 IS NOT NULL THEN [[x1*100, y1*100, x2*100, y2*100]] END AS regions`.
`fallback_image: {"ref": "art_…", "alt": "…"}` replaces the placeholder on rows
without an image. Exports show `fallback`:
`{"type":"gallery","title":"Cars","image_purpose":"car_picture","items":{"query":"SELECT id, photo AS image, name AS title, plate AS caption FROM garage.cars"},"link":{"param":"car","value":"id"},"empty":"No cars yet.","fallback":"Your cars."}`.
A `data_table` column `link`, `map` and `calendar` accept the same params.
Give inputs a human `label` (with diacritics), optional `description` and
`placeholder`; mark rarely used ones `advanced: true`. Number, text and file
inputs accept `required`; empty optional numbers arrive as null. A number/text
`default` may be `{"bind": "{{ data.<source>... }}"}` to prefill current values,
for example estimated grams at home:
`{{ data.state.baseline.grams - days_between(data.state.baseline.as_of, now()) * data.state.settings.consumption_g_day }}`.
`now(timezone="UTC")` is the evaluation time, one instant per evaluation; it does
not tick, may be reused for up to 60 s (5 min as a stale fallback) and is taken
again at submission, so the workflow gets the submission-time value.
Use action-level `require_any: [["photo", "name"]]` for "photo or manual entry".
Workflow context strings are capped at 32 kB: save large state as artifacts or
RFC 6902 patches and pass references, not whole documents, between steps.

The state schema has `baseline.grams`, `baseline.as_of`, `accounting.delivered_g`
and `settings.consumption_g_day`. History is a CSV/Parquet with
`id,purchased_at,product,grams,price`. Publish history first and substitute the
returned artifact ID below; `HISTORY_ARTIFACT_ID` is a template slot, not an ID.
The real history does not yet exist. The test history is synthetic, not evidence
of real purchases. Do not publish a template before resolving its source IDs.

```json
{
  "type": "dashboard",
  "title": "Coffee inventory",
  "timezone": "Europe/Prague",
  "data_sources": {
    "state": {"artifact": "art_dd88f4ff0cfd453b8d980e3f24f1fb9b"},
    "history": {"artifact": "HISTORY_ARTIFACT_ID"}
  },
  "params": {
    "period": {"type": "date_range", "default": "last_90_days", "max_span_days": 730},
    "coffee": {"type": "enum", "multiple": true, "options": {"bind": "{{ data.history | map(attribute='product') | unique | list }}"}},
    "search": {"type": "text", "default": "", "max_length": 120}
  },
  "actions": {
    "calibrate": {
      "label": "Calibrate stock",
      "description": "Set a new measured baseline and reset deliveries counted since it.",
      "confirm": true,
      "inputs": {
        "grams": {"type": "number", "min": 0, "max": 5000, "default": 1000},
        "as_of": {"type": "datetime", "default": "2026-11-09T00:00:00Z"}
      },
      "workflow": {"steps": [{
        "name": "save", "type": "tool_call",
        "tool_call": {
          "tool": "artifact_write", "allow_side_effects": true,
          "args": {"supersedes": "{{ sources.state }}", "patch": [
            {"op": "replace", "path": "/baseline/grams", "value": "{{ inputs.grams }}"},
            {"op": "replace", "path": "/baseline/as_of", "value": "{{ inputs.as_of }}"},
            {"op": "replace", "path": "/accounting/delivered_g", "value": 0}
          ]}
        }
      }]}
    }
  },
  "blocks": [
    {"type": "hero", "title": "Coffee inventory", "dek": "Baseline and delivered stock; synthetic purchase history in this example."},
    {"type": "date_range", "param": "period", "title": "Period"},
    {"type": "select", "param": "coffee", "title": "Coffee"},
    {"type": "search", "param": "search", "title": "Search purchases"},
    {"type": "metric", "label": "Recorded stock", "unit": "g", "value": {"bind": "{{ data.state.baseline.grams + data.state.accounting.delivered_g }}"}},
    {"type": "metric", "label": "Daily consumption", "unit": "g/day", "value": {"bind": "{{ data.state.settings.consumption_g_day }}"}},
    {"type": "chart", "title": "Purchased grams", "source": "Purchase history artifact", "observed_at": "Evaluation time", "spec_version": "cognis.chart.v1", "chart_type": "bar", "series": {"query": "SELECT product AS x, sum(grams) AS y FROM history WHERE purchased_at::TIMESTAMPTZ >= $period[1]::TIMESTAMPTZ AND purchased_at::TIMESTAMPTZ < $period[2]::TIMESTAMPTZ AND (len($coffee)=0 OR product IN (SELECT unnest($coffee))) AND contains(lower(product), lower($search)) GROUP BY product ORDER BY product"}},
    {"type": "data_table", "title": "Purchases", "row_key": "id", "rows": {"query": "SELECT * FROM history WHERE purchased_at::TIMESTAMPTZ >= $period[1]::TIMESTAMPTZ AND purchased_at::TIMESTAMPTZ < $period[2]::TIMESTAMPTZ AND (len($coffee)=0 OR product IN (SELECT unnest($coffee))) AND contains(lower(product), lower($search)) ORDER BY purchased_at DESC"}},
    {"type": "callout", "title": "Stock accounting", "text": "Recorded stock is baseline plus delivered grams, not an estimate after consumption. History below is a test fixture until real history is published."},
    {"type": "action", "title": "Measured stock", "run": "calibrate"}
  ]
}
```

Enum `options` of a param or an action input may also be a query, which is the
way to offer choices from a DuckDB or SQLite source ("which car", "which
person"): `"options": {"query": "SELECT id AS value, name AS label FROM g.cars ORDER BY name"}`.
Return one column, or `value` and `label`; readers see the label and the value is
sent. Keep values stable keys (IDs), not display text. At most 2000 rows; NULL
and repeated values are dropped and the query order is kept. A failing options
query fails the document write with its reason; for readers only that control
shows an error. Action submission runs the query again and refuses any value it
does not return.

`$period` is a bound two-element list, indexed from one by DuckDB. The endpoints
are resolved server-side to `[start,end)` in the document timezone. Use supplied
values only through bindings. An option that disappears remains selected and
invalid: dependent blocks show no data rather than broadening the selection.

Return raw numbers from sources and queries, and format them in the document:
`number_format: {"locale": "cs-CZ", "grouping": "."}` at the top level, and
`unit` (a Grafana unit ID such as `currencyCZK`, `masskg` or `ms`, or a custom
notation such as `suffix: Kč/m²`) with optional `decimals` on chart `y_axis` or
series, metrics and table columns. A `data_table` column with `"footer": "sum"`
(or `avg`, `min`, `max`, `count`) totals the filtered rows. A metric `value`
query can return a `tone` column (`positive`, `warning`, `critical`, `info`,
`neutral`) to color the card, for example
`SELECT sum(amount) AS value, CASE WHEN sum(amount) > 0 THEN 'positive' ELSE 'critical' END AS tone FROM ledger`.

For a Grafana Stat card, return the change as a raw number in a `delta` column
and set `delta_unit` (`percent`: 12.5 means 12.5 %, or `value`: in the metric's
unit); the card adds arrow, sign and colour. Set `delta_polarity:
"lower_is_better"` for costs and consumption. A `delta_detail` column adds a
hover/tap explanation such as the absolute change. An optional `sparkline`
query returning `x`, `y` (with `sparkline_time_bucket`, a chart `time_bucket`)
draws the trend under the value. Keep a text `delta` without `delta_unit` for
remarks that are not a change.

A hero `dek` query returns one row with a text `value`; a markdown `content`
query returns at most one row whose `value` is Markdown (NULL or no row shows
nothing), for a sentence with emphasis computed from data. Escape collected text
in it (`regexp_replace(title, '([\\`*_\[\]()!<>#~|])', '\\\1', 'g')`).

Jinja supports `sum,min,max,avg,round,selectattr,rejectattr,map,sort,groupby,unique,
first,last,count,list`, the helpers `date_bucket`, `days_between` and `now`, and
`*` between numbers. It reads JSON-like values only. A binding is expressions
only: `{% if %}` and `x if cond else y` work, `{% set %}` and `{% for %}` are
refused. `first`/`last` of an empty selection is null, so
`{{ (data.cal.days | selectattr('day', 'equalto', params.day) | first).name if data.cal.days | selectattr('day', 'equalto', params.day) | first else '' }}`
is safe while a param is still unset. A binding that resolves to null, `""` or
`[]` makes the block empty (an empty bound markdown block shows nothing); a write
is refused only when a binding fails, and the error names the failing block and
the cause. `data_table.rows` may bind a JSON array of objects; fields that are
not columns, `row_key`, link values or row-action references are dropped. Use
SQL for sources larger than the Jinja input/row budget. Use `data_sql` in deterministic steps for
tabular refreshes and button writes. To refuse an invalid write, end the batch
with a check such as `SELECT CASE WHEN … THEN error('Why it was refused') END`:
nothing is published and the reader sees that text (one line, at most 500
characters); other SQL errors stay generic. The JSON object recipe above still uses
`artifact_write` with a patch. See **SQL and exploration** in the Rich
deliverables guide for publishing a table from an executor session.

A DuckDB source is the schema `<source>` of its tables and of the views stored
in the file. Put logic shared by several queries in a view
(`CREATE VIEW j.v_open AS SELECT … FROM items WHERE …` through `data_sql`) and
query `j.v_open`, instead of repeating a CTE in every query. Inside a view, name
the source's own tables and views without a schema; read only `range`,
`generate_series`, `unnest`, `json_each` or `json_tree` as table functions; do
not call `current_setting`, `getvariable`, `getenv`, `error` or a macro (also
`current_actor()`); write `JOIN … ON true`, not `CROSS JOIN`, next to other
joins. A view that breaks a rule is left out: blocks that read it fail and the
write error says which view and why.

Filter state is per view in the URL/local storage. Share view includes it;
saving defaults creates an ordinary CAS-checked revision. Source updates arrive
over WebSocket (app) or SSE (standalone/public). Do not add polling.
