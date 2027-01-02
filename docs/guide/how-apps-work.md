# How Cognis apps work

A Cognis app is a set of pages that your agents keep up to date for you. You
read it, tap things in it, and talk to an agent about it.

Three apps come with Cognis:

- [Work board](work-board.md) shows your team's work from all the places it
  arrives in, and what is yours to do now.
- [Journal](journal.md) remembers promises, reminders and things you wait for,
  and wakes the right agent when something is due.
- [My Day](my-day.md) writes a morning and an evening page about your own day.

An app is a ready-made frame, not a finished product. What you install, the
**package**, is the same for everybody. Your agent connects it to your sources and
fits it to you.

## The layers

![Four layers, from bottom to top. The Cognis platform has agents, skills, workflows, schedules, data files, Rich documents and packages, and every app uses it. The app package has a settings form, data tables, workflows, pages and a setup guide, and is the same for everyone. An optional preset adds the words of one field, such as kinds, statuses and areas. One person's setup holds their sources, agents, criteria, permissions and hours](../assets/images/cognis-app-layers.svg)

Each layer uses the one below it. Something that only you need goes into your
setup, never into the package. The two are kept apart, so an update can replace
the package and start from your saved settings.

## The building blocks

Apps are made of these parts. You can use each part without an app too.

| Part | What it is |
|---|---|
| **Agent** | An assistant with its own instructions, memory, tools and limits. An app can make one: an agent template such as Assistant or Coding agent. |
| **[Hook](agent-hooks.md)** | Work an agent does on its own at a moment such as a quiet chat. An app can bring hooks and turn them on for your agents. |
| **[Skill](tools-and-skills.md)** | Written know-how that an agent loads when it needs it, for example how to read one of your systems. It can bring its own tools. |
| **[Workflow](workflows.md)** | A list of steps. A step can be a fixed tool call, a program or a condition, or it can hand the work to an agent. |
| **[Schedule](schedules.md)** | Starts a workflow at set times. |
| **Precheck** | Fixed steps at the start of a scheduled workflow that check if there is anything to do. If not, the run ends there. No model is called. |
| **Data file** | The app's memory, usually a small database in one file (DuckDB). Each change is kept as a new revision. |
| **[Rich document](rich-at-a-glance.md)** | The pages you see. They read the data file live and have buttons. |
| **Action** | What a button in a document does. |
| **[Package](packages.md)** | The parts of an app in one installable unit, usually with a settings form. A package can also bring only skills, or make one agent (a template). |
| **[Integration](integrations.md)** | A package that connects your account at a service (Google, GitHub, Telegram…) once. An app that needs a calendar or mail names what it needs, and you pick which integration gives it. |
| **Preset** | An optional set of words and rules for one field of work. |
| **[Store](https://store.cognis.run)** | Where you find more packages. People in your Cognis can share theirs as well. |

## How the parts make an app

Take the Journal as an example.

1. A **schedule** starts every 30 minutes during the day, unless you chose other
   times.
2. A **workflow** reads the mail, calendar or chats you connected. These are
   fixed steps, so no model is called.
3. New things go into the **data file**.
4. A second workflow checks if anything is due. Only then does it start an
   **agent**.
5. The **Rich document** shows the result as soon as the data changes.

This split keeps an app cheap. Fixed steps do the reading, sorting and saving. A
model is used where something has to be understood, judged or written.

It also keeps the pages stable. In daily use, agents change the data and not the
layout. The layout changes when you update the app.

## How an agent sets one up

You can fill in the settings form yourself, or ask one of your agents.

Every bundled app carries a setup guide written for agents. The guide says what
to ask you, how to connect sources, how to test the setup and how to maintain
it. The agent then works in these steps:

1. It asks what you need and which places the data comes from.
2. It fills in the settings and computes a **plan**: every schedule, workflow,
   permission and document that will be made or changed.
3. It applies the plan if you asked it to do the setup. If you only asked what
   would change, it shows you the plan and stops.
4. It connects the sources, runs the app once and checks the result with you.

To read your mail, chat or calendar, the agent needs a tool or a skill for that
system. If it has none, connect one first: see [Tools and
skills](tools-and-skills.md).

[Packages and apps](packages.md) describes plans, approvals, updates and removal.

## What happens when you tap a button

![After a tap, Cognis checks that you may act, that the values are valid and that the action has not changed. It records the run. Then one of three things happens: fixed steps save the change without a model, an agent step does work that needs judgment, or a chat answers a question. Steps write a new revision of the data file, and the page updates by itself. A chat answers in its own conversation](../assets/images/cognis-action-tap.svg)

Suppose you mark an item as done.

1. The row can disappear at once, so you do not wait.
2. Cognis checks that you are allowed to act, that the values are valid, and
   that the button still does what you saw. If the document changed that action
   in the meantime, you are asked to reload.
3. The run is written down: which reader tapped, on what, and when.
4. The steps behind the button run. "Done" is one fixed step that saves the
   change. No model is called.
5. The data file gets a new revision and every open copy of the page updates.
6. If the action has an undo, a bar offers it for a few seconds. If it failed,
   the row comes back and you can try again.

Other buttons do more. One can start an agent step, for example to write a
draft. Another can open a chat, for example to explain a number. These use a
model.

An action runs with the rights of the document's owner and its agent, not with the
rights of the reader who taps. The owner is the person who set the app up, also
when it is in a project. A reader who may tap can therefore cause changes that they
could not make on their own. Give that right only to people you trust with it. The
section "What buttons can do" in [Rich documents at a
glance](rich-at-a-glance.md) lists who may tap.

## What is generic, preset and yours

| App | In the package (same for everyone) | Preset | Your setup |
|---|---|---|---|
| **Work board** | The families of work, such as *task* and *request*, and the rule "a finished source closes the item" | `engineering` adds the kind *review request*; the other preset is `general` | "Read the team chat every 30 minutes and the invoice list every 15" |
| **Journal** | Items with an owner and a time to look at them again | None | "Bills go to the finance agent; quiet from 22 to 7" |
| **My Day** | A morning and an evening page, and the rule that a story needs a source | None | "News about renewable energy, at 7:30, for Lisbon" |

A simple test tells you where something belongs. If another person in another job
would need it as well, it belongs in the package. If only people in the same
field need it, it belongs in a preset. Everything else is your setup. Ready-made
connections to well-known products are the exception: they come with the package, and
you use them only if you have that product.

### Where the packages are not fully generic

No bundled package contains anything about one person or company. Some parts do
depend on a certain product, language, country or working week:

- **Languages.** The three apps come in English and Czech. The Work board recap
  can be written only in these two, because the check of its sentences knows
  only them. Your own items stay in the language they were written in.
- **Work board.** The full morning read runs from Monday to Friday. You choose
  the time, not the days. In the settings form, labels are in English and Czech
  together. Dates are written day first in some places. An automatic test looks for
  a list of software words, such as *deployment*, and fails when one gets into the
  package outside the presets.
- **Journal.** A *check* reads one source. The ready-made checks read Gmail, Google
  Calendar, Todoist and chats bridged to Matrix (a chat system). They are optional.
  Any other source works through a check that your agent writes. Two product rules
  are built into the package: skipping certain senders works only for Gmail, and
  skipping certain chat rooms only for Matrix.
- **My Day.** Built-in calendar and mail reading needs a Google Workspace
  connection. Other calendars and mail come in through a data file. The weather is
  from Open-Meteo, stock indices are from Yahoo Finance, and exchange rates are
  from Frankfurter. Rates to the Czech crown come from the Czech National Bank. The
  example coordinates in the settings form are those of Prague.

## How the three apps work together

They answer different questions:

| App | Question | Whose | Who writes it |
|---|---|---|---|
| **Work board** | What work is there, and what should I do next? | A project, or only you | Your sources, through one agent |
| **Journal** | What must not be forgotten, and when is it due? | You and your agents | Agents, checks and you |
| **My Day** | What matters today? | You | One agent, twice a day |

Work board follows things that live in other systems. When such a thing is
finished there, it closes on the board. The Journal holds things that live
nowhere else, such as "I promised to call back on Friday". My Day keeps no list
of tasks. It keeps its written editions and shows the tasks of the Journal.

These connections exist today:

- **Journal and My Day.** My Day shows the open items of your personal Journal live.
  If you allow it, you can finish and snooze them there, and the change is made in
  the Journal. Both apps show the same counts.
- **Work board and Journal.** The board's agent can read a Journal that you name
  when it decides what is important, if it has access. The board cannot write to
  the Journal, and there is no button that jumps between them.
- **Work board and My Day** are not connected yet. The setting that offers the
  board's plan to My Day is only stored.

You can use any of them alone.

## Make your own

You do not need a package to get an app. Ask an agent for a page about your data,
for example a training log. Later you can turn it into a package and share it.
[Rich documents at a glance](rich-at-a-glance.md) shows what a page can contain,
and [Packages and apps](packages.md) explains sharing.
