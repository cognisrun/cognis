# Packages and apps

A package is an app in installable form. It can also bring only skills. [How Cognis apps
work](how-apps-work.md) explains what is inside one; this page is about finding,
setting up, updating, sharing and removing them.

Three apps come with Cognis:

| App | What it does |
| --- | --- |
| [Work board](work-board.md) | One board for work that arrives in many places: what is yours now, what waits, and what agents do for you |
| [Journal](journal.md) | Promises, reminders, decisions and things you wait for, handled when they are due |
| [My Day](my-day.md) | A morning edition and an evening recap about your own day |

Cognis also comes with [integrations](integrations.md): Google Workspace,
GitHub, Notion, Linear, Todoist and Telegram. You connect
them once, and apps that need a calendar, mail or tasks use them.

When Cognis includes a newer version than your saved setup, choose **Update**
in Apps or the Store. Your settings carry over. If the plan has warnings,
review them before confirming.

In the [Store](https://store.cognis.run), try **Coffee brewer**.
Pick a method and a recipe, then brew with a step-by-step timer.
In **Car service book**, select
a car from the gallery and use **Illustrate** to give it a picture. Add
portraits in **Family tree** or record each day in **Year in Pixels**.

| Coffee brewer | Car service book | Family tree | Year in Pixels |
| --- | --- | --- | --- |
| ![Brew methods](../assets/screenshots/coffee.webp) | ![Car gallery](../assets/screenshots/car.webp) | ![Portraits](../assets/screenshots/family.webp) | ![Daily colours](../assets/screenshots/year.webp) |

A package bundles a skill, tools, workflows, document templates and the
schedules and access they need. People can also share apps they build here.
Each person sets a package up for themselves. One setup is a
**configuration**; a package with an app opens as an app.

## Set up, change and remove

Open **Apps** and choose **Store**: search, or browse Discover, Categories and
Installed. A package's page shows screenshots, what is new in each version,
what it can do and its details. Choose **Set up**, fill in the form, then
review the plan: every schedule, workflow, access grant, setting and document
the setup creates or changes, with the fields that change. Nothing happens
until you **Apply** it. A plan is applied exactly as reviewed or not at all;
when something changed in the meantime, apply refuses it and you review a new
one.

Apps lists your setups as tiles; one that needs attention comes first and shows
a health dot. To change a setup, open its app, change the settings and apply
the new plan.
Some apps let you pick a **Profile** next to an agent, so routine work of the app
can run with a cheaper one. Left empty, the agent's own setting applies. Changing it
keeps the app's schedules and their state. The app's settings are the only place for
it: a schedule an app owns cannot be edited on its own.
**Remove** deletes the schedules and workflows the setup owns and the access it
added. Data and documents stay in your Library, unless you tick **Also delete
app data (moved to Trash)**: then the app's documents, data files and pictures,
made or adopted, move to Trash, where you can restore them until the Trash
period ends. Anything something else still uses (another app, a document or a
workflow outside the app) or that you share with other people stays, and the
plan's details say why. An agent an app made always stays yours; hooks the app
turned on go off or stay on as the app says in the plan.

An app can also make an agent (an agent template, offered under **New agent**) and
turn hooks on for your agents. Unlike documents and schedules, you may change such
an agent and its hooks directly: the app's updates then leave the parts you changed
alone, and the plan marks them **changed locally**.

While an app is installed, its documents, data, workflows and schedules belong
to it. You cannot move them to Trash, revise its documents, change the tables
or views of its data, or edit or delete its workflows and schedules outside the
app: change the app's settings or its next version instead, or remove it.
Adding, changing and removing rows, document actions and turning a schedule
off or on stay as before; the app keeps a schedule you turned off turned off.
An app's own tools still keep values it derives from its data current, such as
the tools Journal's collection may use after you add a check.

Each item an app's removal moved to Trash is restored on its own: restoring a
document brings back the document, and its data only when you restore that too.

A document changed outside the app before this protection existed is kept as
it is; the plan says so.

## Personal setup and data labels

Use `"personal_only": true` inside `app` to refuse project setup. For example,
a private weekly review can use a personal dashboard rather than exposing
notes to project members. The app manages access to its dashboard and
ledger. Do not rely on Library sharing, public links or live export.

### Optional sources and actions

A personal bundled app can request an owner's active personal setup by
package and resource. Example on a `rich_document`:

```json
{"optional_sources":{"journal":{"package":"cognis.journal","resource":"journal",
 "enabled_by":"show_tasks","blocks":"tasks.json","actions_by":"allow_changes",
 "actions":["done"]}}}
```

Declare both switches as boolean settings. `tasks.json` is a Rich block
array using the `journal` query alias. Missing setup omits these blocks;
multiple matches require resolution. Reapply after installing the provider.
No grant is added. Published apps cannot import another setup this way.
A source block may carry `"$at": N`: it and the blocks after it then go before
block `N` of the page as the template wrote it, so a source can place blocks in
several spots of one page.

The provider opts in with `"action_exports":{"journal":"actions.json"}`.
The file maps names to ordinary Rich action definitions. Use `${source}`
for the provider ledger ID. A list can use `"row_actions":[{"run":"done",
"inputs":{"id":"id"}}]`. Only enabled actions are embedded at setup.
Reapply to refresh the embedded definitions or disconnect them.

On a `duckdb_artifact`, `"use_package_label": true` labels the new file with
the app's own namespace. For example, `local.example.weekly-review` creates
`local__example__weekly_review`. The label grants no access. It does not
relabel existing files. Both options default to false.

## Publishing editions as data

Keep the dashboard bound to the ledger lineage. In a scheduled program use
the trigger time in its configured zone, not the retry time. For example, a
newsletter could use `(configuration, local_week, issue)` as its unique key.
Insert the issue and all its stories in one `data_sql` commit, with
`expected` taken from the read's `source_vector` artifact ID. Enforce required
fields with table constraints and cross-row rules in `cognis_guard`. A failed
check rejects the entire write.

See `cognis/system_skills/my-day/` for the v14 example: a morning edition
requires a decision, an evening summary requires a recap, and a story must
belong to an edition. The row is its own receipt. On a confirmed conflict
re-read and check for duplicate or superseded work. After a lost response,
reconcile the receipt before any new attempt. This is an app pattern, not a
new document format or a controller version requirement.

## Apps in a project

A new setup can live in a project you can work in (member or above): choose the
project in the form, or open the project's **Apps** tab and **Set up an app in
this project**, which carries the project through the Store into the form. The
agents you can pick are your own agents that are assigned to the project. People
in the project can open the app and read its health and what it set up; only the
person who set it up can change or remove it, and the app says who manages it. An
existing app keeps its project.

## Apps shared in this Cognis

An app another person published appears under **Shared in this Cognis**, and
under **For your projects** when it was made available to a project you are in.
Open it and choose **Get**: the sheet lists what the app can do, and for an app
that runs its own programs it says so and names the publisher. Each person gets
an app for themselves; making it available to a project or to everyone only lets
those people find it. An app you got goes straight on to **Set up**.

When the publisher releases a newer version that can do more than before, the
app page shows **Update needs your OK** with what it could do and what it can do
now. Choose **Update** to approve the changes for a configured app, or
**Accept** for a release without a setup. Updating an app keeps its settings,
shows the plan and opens the updated app. If the plan has warnings, review
them before confirming. Under **Information**,
**Who has it** lists you, your projects and everyone with the version, and
**Remove** takes the app away from the ones you manage; it refuses while setups
still use it. **Make available to…** offers a project you manage, or everyone
if you are an admin. The **Installed** tab lists the apps you got with **Update**
and **Remove**.

The publisher sees **Who can see this app** (only them, some projects, some
people or everyone) and can **Withdraw** a version from the version history.
A version in use cannot be withdrawn. Pictures and videos in a publisher's
description and notes are not loaded; they appear as text.

## Apps from Cognis Store

Cognis also lists the apps of Cognis Store (store.cognis.run) with the source
**Cognis Store**. Get, Make available to, Update and Accept work as for apps
shared in this Cognis. Cognis reads the store's signed index, checks it against
keys built into Cognis and refuses an index older than one it already saw; an
app's archive is downloaded only when someone gets it, and must match the index.
Pictures come through Cognis, so your browser never contacts the store.

The Store shows these apps in a *New on Cognis Store* row, with the publisher's
verified mark. Get is bound to the version it showed: if the store's release
changed meanwhile, nothing is added and the page shows the new version. When
the store cannot be reached, Discover says so once and still lists everything
else.

A version that needs a newer Cognis is shown but cannot be got (the button says
which Cognis it needs). When the store
stops listing a version, or cannot be reached, nobody new can get it, but
copies already got and their setups keep working, and people who have the app
still see its page.

An app's page links to its website, support and **Source code** when the package
names them (`homepage`, `support` and `source` in the `store` block of
`cognis-package.json`; `source` must be an `https` address). Cognis before 0.28.0
refuses a package that sets `source`, so a version that sets it must declare
`requires_cognis` 0.28.0 or later; the validator checks this.

The store's own apps are developed in public in
[cognisrun/cognis-apps](https://github.com/cognisrun/cognis-apps). A change to one
starts there as a pull request; after the merge a maintainer tags the version and
the store imports it.

Admins turn the store off with `packages.official_store.enabled` (on by
default; Settings → System → Packages → Cognis Store); Cognis then never
contacts it. `packages.official_store.url` changes its address (an `https`
origin without a path); whatever is fetched from it must still verify against
the built-in keys.

## Apps from other Cognis instances

People on another Cognis can offer the apps they made to you. Such apps appear in the
Store under **From other Cognis instances**, with the name of the person who made them
and their handle, such as `@alice@cognis.example.org`. The section exists only when
[your administrator trusts](settings.md#federation) another instance, and
that instance trusts yours.

Open an app to read what it can do, and choose **Get**. You get your own copy with your
own data: nothing of it runs on the other Cognis, and the person there does not learn who
got it. Your Cognis reads what the app can do from the app itself and checks it like
every other app. **Cognis Store has not reviewed these apps**, so get only those of people
you trust. An app of yours, or of Cognis Store, with the same name is a different app, and
neither changes the other.

Updates work as for other apps: one that can do more waits for your OK. When the other
Cognis does not answer, the Store says so and shows what it offered before. When it is
gone, or no longer trusted, your app keeps working without updates, and you can remove it
at any time. Nobody else can get it then.

**Offer your own app.** Open your published app in the Store and turn on **Offer on
trusted instances**. Everyone in your Cognis has to be able to see the app first. People on
the instances that yours trusts can then get it, with your name and handle on it. Their
Store can take about five minutes to show it. They get the whole package with its
instructions, programs and pictures, so check that it holds nothing private. Turning the
switch off, withdrawing a version or showing the app to fewer people ends the offer at once.
Copies that people already have stay with them.

An agent does all of this with the package tools. It offers or gets an app only in your own
chat, when you asked for it.

## Adopt an existing setup

**Adopt existing** takes over something set up before packages existed, such as
a journal created with the earlier `journal_setup` tool. The plan finds the
schedules, workflows, access and documents that belong to it and keeps their
settings. When two schedules fill the same place, the plan asks which one to
keep; the other is left alone. Only apps that come with Cognis can adopt; apps
from a project or Cognis Store always start a new setup.

Apps from a project, this Cognis or Cognis Store only act on what their setup
made and on the documents you pick. They make their own schedules and never take
over, change or delete one of yours, and they give agents access only to their
own data. Their dashboards, actions and schedules use only the app's own data
and the documents you choose in the setup form; an app can't be pointed at
another document through a text setting. Their documents show only files the
app labelled itself. Applying a plan checks this again for every change.

## Languages

An app that comes in several languages shows them on its page and asks for one
in its setup form. The form suggests the language you chose for Cognis
(Settings → Display) when the app has it; with **Auto** it suggests the app's
own default language. The app's documents and the labels it adds to your data
use that language; text an app has not translated shows in its default
language. Choosing another language later updates its documents through a
normal plan. The app's store page and card are shown in your Cognis language
when the app has it, text by text: what the app has not translated shows in its
default language.

## Agents

Agents manage packages like schedules and workflows. Ask one to set up or
change a package: it reads the package with `package_get` (including a short
brief on what to agree on), computes a plan with `package_plan`, applies it with
`package_apply` and tells you what changed. Ask only what would change, and it
shows you the plan instead; you can apply it later in the app, or ask the agent
to. The package tools are not loaded into every chat; agents find them through
tool search when they need them.

An agent's apply goes through the same checks as yours (the plan it computed,
exactly, or nothing) and guardrails review it like other changes an agent
makes. Schedules it creates or changes run with your approval only when it acts
for you in your own chat, as with `manage_schedules`; from a task step they do
not, and a plan computed there cannot restore approvals. The review of an
applied plan shows which agent applied it. The API accepts API keys for
packages as for other management.

An agent that tries to change what an installed app owns gets
`resource_owned_by_app` with the app's name (`app`) and its setup
(`configuration_id`), from Trash, `write_deliverable`, `data_sql` and the
workflow and schedule tools alike. To remove an app with its data, it plans
the removal with `package_plan` action `remove` and `trash_data: true`.

To change a document of an app you made from a document, the agent changes the
app: `package_export`, edit the document's template in the app's source
(`documents/<slug>.rich.json`), `package_release`. The plan updates the same
document as its next revision, so its links, history and live data stay, and
its diff shows exactly what changes. If the document was changed outside the
app since the app last wrote it, the plan says so before you apply. Apps made
before documents had templates get one first: a release whose template is the
document as it is now plans no change to it. A document of an app can declare a
chat, but not one that may revise it (`allow_revisions`): only the app changes its
document.

## When an apply fails

Apply runs the operations in order and stops at the first failure. The setup
is then marked **needs attention** with the reason. Review a new plan: it
starts from what actually exists and finishes the setup.

## Health

If an agent set up or changed schedules without your approval, choose **Approve**
in **Your apps** or the app's Health card. Review **Restore your approval** for
each schedule and any other changes, then choose **Apply**. This uses your saved
settings. Only the owner can do this in the app. It does not rerun missed work.
Agents see the affected schedule IDs in `package_apply` under `needs_owner_approval`.

Cognis tells whether each setup works: **ok**, **warning** or **error**, with
the issues behind it. An app's page shows them in its health card, with what to
open or plan next; **Check again** reads them anew. Ask an agent whether an app
works, or read it from the
packages API (each setup in the list carries its status; one setup carries the
issues). Health is checked on every read, from what Cognis already knows;
nothing runs in the background.

| Issue | Severity | Means |
|---|---|---|
| Apply failed | error | The last change stopped part way; review a new plan. |
| Missing | error | A workflow, schedule, document or data file of the setup was deleted or moved to Trash, or an agent lost access to the data. A new plan recreates what it can. |
| Schedule off | warning | A schedule the setup expects to run is turned off. Turn it on again with a new plan, or change the settings so the setup keeps it off. |
| Run failed | error | The latest run of one of its schedules failed; open the task to see why. |
| Run waiting | warning | The latest run waits for your answer or approval. |
| Profile not available | warning | A profile chosen in the settings was deleted or turned off. The app goes on with the agent's own setting; choose another in the settings. |
| Data out of date | warning | The app has not read one of its sources for too long. The issue names the source. |

An agent you ask checks the issues and the tasks behind them before it answers.
