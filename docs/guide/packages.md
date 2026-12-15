# Packages and apps

**My Day** and **Journal** come with Cognis.

**My Day:** A morning edition and an evening recap your agent writes for you,
with your agenda, news picked for your interests and live Journal tasks.
In Journal, filter lists by kind or open the Garden to see flowers and weeds.

![Journal Garden with sample data](../assets/screenshots/journal.webp)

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
**Remove** deletes the schedules and workflows the setup owns and the access it
added. Data and documents are never deleted: they stay in your Library.

A document you changed yourself after the package created it is kept as it is;
the plan says so.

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
now; the old version keeps running until you **Accept**. Under **Information**,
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

Admins turn the store off with `packages.official_store.enabled` (on by
default; Settings → System → Packages → Cognis Store); Cognis then never
contacts it. `packages.official_store.url` changes its address (an `https`
origin without a path); whatever is fetched from it must still verify against
the built-in keys.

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

## When an apply fails

Apply runs the operations in order and stops at the first failure. The setup
is then marked **needs attention** with the reason. Review a new plan: it
starts from what actually exists and finishes the setup.

## Health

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

An agent you ask checks the issues and the tasks behind them before it answers.
