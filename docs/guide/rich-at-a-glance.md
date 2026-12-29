# Rich documents at a glance

A Rich document is a page that an agent builds from ready-made elements: text,
tables, charts, maps, buttons and more. It can be a one-off report, a dashboard
that follows live data, or a whole app with several pages.

The agent says what is on the page. Cognis draws it and fits the built-in elements
to a phone or a desktop, to light or dark, and to your theme.

This page is the short version. The full reference is in
[Rich deliverables](rich-deliverables.md). "Rich document" and "Rich
deliverable" are the same thing.

## What a page can contain

These are all the elements, by what they are for. The names in `code` are what
an agent writes.

| Group | Use it for | Elements |
|---|---|---|
| **Text and structure** | Headings, prose and the order of the page | `hero`, `section`, `section_header`, `markdown`, `callout`, `quote`, `divider`, `stack`, `columns`, `grid`, `card`, `card_grid`, `tabs`, `accordion`, `modal` |
| **Numbers and lists** | Key figures, tables, charts and lists you can act on | `metric`, `chart`, `table`, `data_table`, `key_value` (also `kv`), `status`, `status_grid`, `dashboard` |
| **Evidence and choices** | Research with sources, and comparing options | `research_answer`, `evidence_report`, `claim_cards`, `source_list`, `comparison_matrix`, `decision_matrix`, `product_comparison` |
| **Time and steps** | Plans, schedules and guides | `timeline`, `calendar`, `day_agenda`, `steps`, `step_timer`, `checklist`, `incident_timeline`, `incident_checklist` |
| **Pictures, places, people** | Photos, video, maps and families | `figure`, `gallery`, `photo_grid`, `video`, `map`, `family_tree`, `person_profile`, `person_grid` |
| **Explaining** | How something works, and checking that you understood it | `model`, `mermaid` (diagrams from text), `code`, `quiz` |
| **Buttons and work** | Doing something from the page | `action`, `actions`, `action_history`, `proposal`, `work_list` |
| **Filters** | Showing less | `item_filter`, `select`, `segmented`, `date_range`, `toggle`, `search` |
| **Links** | Going somewhere else | `link`, `link_preview` |
| **Your own view** | What nothing above can do | `custom` |

`data_table` is the most useful one. The same rows can be a table, cards, a list,
news, a day's agenda, a decision, or `items`: a list where you finish, snooze or
move each row in place.

For each element's fields, see [layout elements](rich-deliverable-blocks-layout.md)
and [data elements](rich-deliverable-blocks-data.md). For advice on arranging
them, see [composition](rich-deliverable-composition.md).

## How data gets in

![Data files such as DuckDB, SQLite, JSON, CSV and Parquet go into a Rich document in two ways: a binding takes one value or a list, a query filters, joins and sums with SQL. The document adds layout, elements, filters and actions. In the app it is live with actions. Through a link it is live, with actions if they are allowed. A PDF or HTML snapshot has no actions. A channel gets plain text and a link](../assets/images/cognis-rich-data-flow.svg)

Values can be written straight into the document. That suits a report that will
not change.

For anything that changes, the document names a **data file** and reads it live:

- A **binding** takes one value or a list from the file, for example the stock
  level.
- A **query** uses SQL to filter, join or sum, for example spending by month.

When the file changes, the open page updates. The agent does not write the page
again. That is what makes a dashboard cheap to keep: the daily job writes data,
not a document.

When you pick a month in a filter, the queries that use it run again. Search and
filters above an item list work faster: they narrow the rows that are already on
the page.

Think about readers before you share. Whoever can read the document sees what its
queries return, also through a public link. Leave out data that they must not see.
Private notes on items are hidden from readers outside, by link or email.

## What buttons can do

A button runs an **action** that the document declares. An action can:

- save a change to the data file, such as marking a row as done;
- run a workflow, which may include work by an agent;
- ask an agent a question in a chat of its own.

An action can ask for values first (text, a number, a date, a choice, a file),
ask you to confirm, change the row at once, and offer an undo. The button then
shows **Started**, **Done** or **Failed**. [How Cognis apps
work](how-apps-work.md) follows one tap from start to end.

Who may act:

| Reader | May tap buttons |
|---|---|
| Owner, in Cognis | Yes |
| Member of the document's project | Yes, by default |
| Someone the document is shared with by email | When **Allow actions** is on for them |
| Someone with a link | When the link has **Allow actions**, and after they join with a name |

Without that right the buttons do nothing. Commenting is a separate right.

One kind of button is stricter in every document: giving an item in a list to an
agent, as on the [Work board](work-board.md). Only the document's owner can do that.

## The same document in different places

| Where | What you get |
|---|---|
| **In Cognis** | Everything: live data, filters, buttons, comments, history |
| **By link** | The live page alone, without your chats, Library or other documents. Buttons and comments only if the link allows them |
| **PDF** | A snapshot for printing. Charts and tables are drawn. Filters and buttons do not work |
| **HTML snapshot** | One file that opens without Cognis, with the data of that moment. Filters and buttons do not work |
| **Live app file** | One file that works offline, with filters and queries but without actions and chat. Only people who may edit the document can make it |
| **Chat channel** | Plain text, because a messenger cannot draw the page |

**A live app file holds all data of its sources, also rows that the page does not
show.** Send it only to people who may have all of it. Personal apps and documents
with private item notes cannot be saved this way.

A few elements exist only on the live page. A PDF leaves them out or prints a short
note in their place.

## When to use a custom view

`custom` holds HTML and JavaScript that the agent writes. It runs in its own closed
frame, separate from the page around it. It gets only the data and the actions that the document gives it. It cannot
load anything from the network, and it cannot see the rest of Cognis. It can ask
Cognis to open a link when you tap one.

Use it when no element can show what you need: a simulator, a game, an unusual
chart. The Journal's Garden page, which draws finished items as flowers, is
one.

Do not use it to change how an existing element looks. Built-in elements follow
your theme, work on every screen and appear in a PDF. A custom view has to do
all of that itself, and in a PDF only its replacement text is shown.
