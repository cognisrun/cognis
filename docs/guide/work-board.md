# Work board

Work arrives in many places: mail, chat, a task list, documents to sign, a
calendar. Work board reads the places you connect, puts the work on one board and
says what is yours to do now.

It suits any kind of office work. It knows no field on its own. You can start
with a set of words for your field, or with none.

![Work board, Today page with sample data: one decision at the top, then the three most important items, each with a reason and a next step](../assets/screenshots/work-board.webp)

## A tour of the pages

| Page | What it answers |
|---|---|
| **Today** | What do I do first? |
| **Board** | What stage is each piece of work in? |
| **Updates** | What happened since I last looked? |
| **Recap** | What did I do yesterday, last week and last month? |
| **Areas** | What is going on in one part of my work? |
| **Agents** | What are agents doing for me, and what came out of it? |
| **Sources** | What does the board read, and did the last read work? |

**Today** starts with the most important item, then the next few: three in all
unless you choose otherwise. Each says why it matters and what the next step is. Below
are what comes next, requests from other people, your own work, what was resolved
since yesterday, and the rest. A side column has the calendar, the agents at work
and promises. **Results to read** shows an agent's answer that asks you something,
until you mark it as seen. Empty parts are hidden.

**Board** shows work in columns, from *Backlog* and *Inbox* to *Done*. It opens
with your items. Switch to everyone's to see the whole project. You can move an
item to another column.

**Updates** is for things to know, not to do: a release, a finished piece of work,
an announcement. What is new since your last look is marked. By default, an update
closes after a week.

**Areas** shows one part of the work at a time, for example *Finance*. You name up
to six areas.

**Agents** lists the work that you started on items. What the board does by itself,
such as reading its sources, is not there. Tap a finished row to open it: the whole
result first, then what was asked, and a button to its chat or task. If only a short
record is left, it says so. **Seen** puts a result away; it does not close the item.

Open an item to see its history. It says in words what changed, and leaves out reads
that changed nothing.

Filters are at the top of most pages. Save the ones you use often as buttons.

| Board | Recap | Agents |
| --- | --- | --- |
| ![Board page on a phone: work in columns](../assets/screenshots/work-board-board.webp) | ![Recap page on a phone: short sentences about yesterday](../assets/screenshots/work-board-recap.webp) | ![Agents page on a phone: finished work with results](../assets/screenshots/work-board-agents.webp) |

## The life of an item

![An item starts where work arrives: mail, chat, task lists, calendar or documents. It is collected by a read-only tool call, by a data file feed, or by a skill, where an agent reads. Only the skill uses a model. Merge joins things with the same link or thread into one item and closes what is finished in the source, without a model. The ledger stores items, links, notes, results and history. After the full morning read, curation uses a model to say what is yours, why and what the next step is. The pages show it. You mark it done, snooze, drop, note, or start an agent, and that is saved in the ledger](../assets/images/cognis-work-board-item-path.svg)

1. **It is found.** The board reads your sources. A message, a task and a document
   become items.
2. **It is joined.** Two things with the same link, or in the same thread, become
   one item. You see one line, not three.
3. **It is judged.** On working mornings an agent looks at the open items that need
   a decision. It says which are your move, why, and what the next step is.
4. **You act.** Mark it done, snooze it, drop it, change its priority, or let an
   agent work on it. Your own order always wins over the agent's.
5. **It closes.** When the source says it is finished, for example a task is checked
   off or your reply went out, the item closes by itself. It also closes when a
   complete read no longer finds it, unless you turn that off for the source. You can
   reopen it.

Marking an item done on the board does not change the source. Something changes
there only when an action that you approved, or allowed in the settings, does it.

An item that you add by hand never closes only because no source knows it. If a
source cannot be read, its items stay as they were and the board says so.

When a source has not been read for three times its interval, and at least 30 minutes,
**Today** and **Sources** say "Not read since …" and the app's health shows a warning.
For a source that an agent reads, only working hours count, so a night or a weekend
is not late. The warning goes away after the next read, or when you remove the source.

## Give work to an agent

Each item offers what makes sense for it, such as **Review**, **Reply**,
**Implement**, **Plan**, **Investigate**, **Follow up**, **Track** and
**Explain**. The most useful two are buttons in the row.

1. Tap one. Add instructions if you want to, and choose the agent if there are
   more.
2. The agent gets the item, its link, its summary and your notes. It opens in a
   small chat, so you can follow it and answer.
3. The item shows that an agent has it. The work appears on **Agents**.
4. When the agent finishes, its result is saved with the item.

Only the person who set up the board can give an item to an agent. Other people in
the project see the finished results on the board, but not the running work or its
chat.

### Ask for something else

**Something else…** is the last choice on every item. Write what you want in your own
words, for example: "Reply that I will look at it next week, and remind me then."

- The agent gets your words unchanged and does everything they ask for.
- Your words are your permission for the steps they name, and for nothing else.
- The agent can also change the board for you, for example snooze the item. For steps
  outside the board, such as sending a reply, it needs the right tool.
- What it did shows in the item and on **Agents**.

A **reminder** brings the item back at the time you asked for, with your reminder as
the reason. It comes back even if its source has closed it in the meantime, and stays
until you mark it done or drop it.

Only a person can start such a request. If an earlier one on the same item is still
open, finish that one first.

### Add work

**Add work** takes a sentence or a few links. The board suggests what to do with
them. Nothing outside the board happens until you apply the suggestion, unless you
allowed that kind of action before.

## The recap

The recap tells what you did, in sentences you can read aloud at a meeting. There
is one for a day, a week and a month.

1. During the morning read, sources that are set up for it also report what you did
   there, for example "approved the poster print". Finished board items count too,
   if their source is marked as holding no chats.
2. An agent writes short sentences from those records.
3. Fixed rules drop a sentence that has no record behind it, or that uses words
   its records do not support.

The rules catch known mistakes, not every one, so read the text before you use it.
Tap a sentence to see its records. You can reword it or leave it out, and copy the
whole text.

The recap is careful. An agent may work in a system under your account. When a source
cannot tell the two of you apart, the recap says "we" and not "I". When a source could not be read
completely, the recap names it. It can be written in English or Czech.

## Who sees what

- The board belongs to a project, or to you alone. Everyone in the project sees
  the same board.
- **Notes** on an item can be read by everyone in the project and by the agents that
  work on the item. A reader from outside, by link or email, does not get them. Agents
  are told not to pass a note on. The board also checks proposed outside actions for
  copied note text, but it can miss some, and it does not see everything an agent
  does.
- The data file keeps edited and deleted notes in its older revisions, and its
  owner can share that file. So never write secrets into a note.
- **Private chats** stay out of the recap. What happened in a chat counts only when
  the source reports at least three people in it, or when you named it as a team
  space.
- The board never makes a public link by itself.

## Set it up

Open or create a project, then ask an agent: "Set up Work board for this project.
My work comes from mail, the team chat and the invoice list." You can also open
the project's **Apps** tab and choose **Work board** yourself, but connecting
sources is work for an agent.

The agent needs a tool or a skill for each of these systems. See [Tools and
skills](tools-and-skills.md). It then sets up:

- **The board agent**, which reads all sources. It cannot be changed later. You can
  name up to four agents that may take work; without a list, the board agent does.
- **Presets**: `general` for requests, approvals, promises, meetings and documents;
  `engineering` for changes to code, reviews, problems, alerts and releases. You
  can take both, or none and use your own words.
- **Sources**, at most 16. For each: how to read it, which of its items count, and
  how often.
- **Whose move it is.** Your names in each source, so the board knows what is
  yours.
- **What matters to you**, in plain words. The morning choice follows it.
- **What may run without asking.** By default, every action outside the board asks
  you first. A message is prepared as a draft that you approve.
- **Areas**, and the time of the morning read (8:30 by default).

## How it works inside

This part is for people who want to know the design.

### Sources and collectors

A source says where work comes from. Its collector says how it is read:

| Collector | How it reads | Needs a model |
|---|---|---|
| `program` | Calls one read-only tool and turns the answer into items with a fixed rule | No |
| `feed` | Copies rows from a data file in the board's own project | No |
| `skill` | The board agent follows a written skill | Yes |

A `program` source suits a system with clear records. A `skill` source suits mail
and chat, where someone has to understand what was asked.

### Sweeps

A **sweep** is one round of reading. The full sweep runs from Monday to Friday in
the morning and reads every source.

Between full sweeps, a precheck checks every five minutes if a source is due.
Each source has its own interval. If none is due, nothing starts. A quick sweep reads
sources that need a model only in the working hours from your settings (8 to 18 on weekdays by default), and at most
every 30 minutes, or less often if you say so, for example once an hour.

You can name one profile of the board's agent for quick reads and one for full reads.
Both are optional. Without them, the agent's own setting applies. Judging the items
and writing the recap always use the agent's own setting.

### Merge

The merge is plain SQL. It joins rows that have the same key, link or thread,
closes what is finished, and lets updates expire. It does not guess from similar
titles. A source whose read failed or
was incomplete closes nothing just because it did not mention it.

A full read that suddenly misses many open items of a source closes none of them at
first. The source says that the read looks incomplete, and the items close when the
next full read does not find them either.

### Curation

Curation is the morning judgement. The agent gives each item a verdict, a rank, a
reason from a fixed list and a next step. It can also join two items that are the
same thing. It cannot add items, and it cannot change your own priority or order.

### Ledger

The ledger is the board's data file, a DuckDB database. A guard checks every write
to it and refuses one that breaks a rule. For example, a sweep cannot change your
notes. The pages are one Rich document that reads the ledger live.

### What needs a model

| Part | Model |
|---|---|
| Deciding what is due, reading `program` and `feed` sources, merging, closing | No |
| Every button that saves something: done, snooze, move, note, seen | No |
| Reading `skill` sources, looking up a message thread | Yes |
| Curation and writing the recap | Yes, after the full sweep only |
| Understanding **Add work** and meeting notes | Yes |
| Carrying out an approved action outside the board | Yes |
| Work that you give to an agent | Yes |

## What is generic and what is not

The package knows eight families of work: task, request, commitment, thread,
meeting, signal, document and update. It knows nothing about code, invoices or
patients. Those words come from a preset or from your setup.

Known limits: the full sweep runs on weekdays only, and the recap knows English
and Czech. [How Cognis apps work](how-apps-work.md) compares the three apps.

## Not built yet

- **Pipelines**, where one item goes through several agents and approvals. You can
  store them in the settings, but nothing runs them.
- A **Week** view and an **Insights** page.
- A button that sends a note to the source as a comment. An agent can still write
  there through an approved action.
- Sending the board's plan to [My Day](my-day.md), and saving a proposal to the
  [Journal](journal.md).
