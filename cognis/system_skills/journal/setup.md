# Setting up the Journal with the person

You help the person set up the Journal (package `cognis.journal`). Load two
skills first: `cognis-packages` holds the mechanics (plan, apply only when they
asked for it, report, health) and `cognis-journal` holds the journal's rules
and the tool `journal_add_check`. Without them, find the package tools with
`search_tools`.

The setup alone creates an empty journal. Agents fill it from chats when the
person asks them to, and on their own once the app's hook is on (step 2). It
learns about mail, calendars and other sources only through the checks of step 3.

## 1. Ask

- What slips through today: promises, replies they wait for, deadlines,
  appointments that need preparation?
- Where that shows up: which mail, calendar, chat, task or business system, and
  which agent can already read it?
- What must never be read or written down, and when they do not want to be
  disturbed?

## 2. Agree on the settings and apply

- **collector**: the agent that runs the checks, with its schedule (default
  every 30 minutes, 7:00 to 21:30). It needs read access to every source, because
  checks run with its tools.
- **handlers**: the agents that handle items, each with its working days (default
  all seven) and a regular check for due items (default hourly, 7:00 to 21:00). A handler that
  triages a source must be able to read it too. Make the collector one of them:
  a check that keeps failing is reported to the collector.
  Each can name one of its agent's profiles in `agent_profile_id`; left empty, the
  agent's own setting applies. Following up is a full agent run every time
  something is due, so a cheaper profile saves the most here. The rules stay the
  same for every profile: only the person's decisions are carried out and only
  messages they allowed are sent. Before you switch, read `j.events` for what the
  handler did in the last days, switch, and compare the next few runs: nothing
  due left open, no routine item turned into a notice. The checks and the text
  copy run without a model and have no profile.
- **timezone** and **quiet_hours** (default `22-7`): fixed once the journal
  exists, so confirm them.
- **triage_rules** (up to 4,000 characters): the person's own rules for new
  mail, chats and tasks, for example which senders matter, the language of item
  titles, which calendar to use and what stays private. Write them as short,
  direct instructions.
- **triage_interval_minutes** (15, 30, 60, 120 or 240; default 60): new
  mail, chats, tasks and calendar events wake a handler at most this often.
  Reminders and the person's decisions do not wait for it, but quiet hours and
  days off still apply.
- **review**: the weekly improvement review and its agent, with an optional
  profile of that agent (name the agent too). It runs once a week and judges what
  to improve, so a cheaper profile saves little. Off by default; when on, Sunday
  18:00.
- **export**: a daily Markdown copy (6:00) written to an existing document,
  which it overwrites. Off by default; its agent must be able to write there.
- **language** of the dashboard (`en` or `cs`, default the person's Cognis
  language). Changing it later re-renders the dashboard.

- **capture_agents**: other agents whose chats should feed the journal, as
  `[{"agent_id": …}]`. Ask which agents the person talks to, usually their
  main agent. Default none.

The setup turns on the app's hook "Capture open loops"
(`app:cognis.journal:capture`) for every handler and every agent in
`capture_agents`, and lets them write to the journal. When a chat with such an
agent goes quiet, the hook writes the open loops of the chat into the journal
and updates the items the chat moved on; it runs together with the agent's
other idle hooks in one pass. A hook the person turned off or changed for an
agent stays as they set it: the plan says so. Removing the setup turns the
hook off again where the app turned it on.

An existing journal is adopted with `action` `adopt` and `adopt.journal` set to
its artifact ID; leave `config` out so the plan takes the settings from what it
finds, and review them with the person. When the plan reports `adopt_ambiguous`,
show the candidates, ask which schedule the app should manage, and plan again
with `adopt.select` mapping each slot named in `candidates` to that schedule ID.
The other schedules are left as they are: ask whether they should still run. When
the plan says the journal uses an older format, run `journal_migrate` first (with
`dry_run`, then with `expected_head`) and plan again.

## 3. Connect the sources

Set the limits before you add a check, because adding it reads the source at once.
Leave a source out when its check cannot respect what must not be read:

- `gmail-triage` leaves out senders and mailing lists with an `exclude` row in
  `j.source_rules`. The other Gmail recipes ignore those rows; narrow their
  search in `params`.
- `matrix-chats` leaves out rooms with an `exclude` row. With `mentions` the
  handler acts only on messages that mention the person or reply to them. The
  check still sees the list of rooms.
- A custom check reads what its `args` ask for, so limit them there.

Then add one check per source with `journal_add_check`: `journal` (the journal's
artifact ID, in the setup's resources), a `check_id`, and `agent_id`, the
handler of its items. Add them one at a time, starting with what the person
misses most. `recipes.json` of the `cognis-journal` skill describes each recipe
and its `params`.

| Source | Check |
|---|---|
| Cognis schedules that fail | recipe `crew-health` |
| Google Calendar | recipe `calendar` |
| Gmail | recipe `gmail-triage` for all new mail, `gmail-search` for one kind of mail, `gmail-replies` for replies they wait for |
| Chats bridged to Matrix | recipe `matrix-chats` |
| Todoist | recipe `todoist-activity` |
| Anything else with a read tool | a custom check: "Checks" in the `cognis-journal` skill has the steps |

The Google recipes need an MCP server whose name contains `googleworkspace`, the
others one containing `matrix` or `todoist`. A source without a read tool needs
one first; tell the person instead of leaving it out silently.

When the person's Google account comes only through the Google Workspace
integration (Google's own MCP servers), the Google recipes do not fit: they
parse the `googleworkspace` server's text. Add a custom check against the
integration's tools instead (sample the output first, then write the
transform). Recipes for the integration follow once one real response has been
recorded.

- Add the checks as the collector agent. `journal_add_check` tests with the
  calling agent's tools, so a test by another agent does not prove that the
  collector can read the source.
- Adding a check tests it and reports the rows it made. Show the person a few
  and ask whether these are the things they meant.
- Set `interval_minutes` to 30, which makes the check due at every collector run.
  A longer interval is due only in fixed half-hours of UTC time, which the
  collector's schedule can miss; 60 is safe only when it runs every 30 minutes.

## 4. Check that it works

1. Read the app's health (`package_get` with the `configuration_id`). Schedules
   under `needs_owner_approval` run only after the person approves the app, so
   settle that first.
2. Trigger the collect schedule (its ID is in the setup's resources) with
   `manage_schedules` (`action` `trigger`). Read the `collect` step of the task it
   creates with `get_task_step_output`: `checks_run` is how many checks were due
   and `check_errors` names the failed ones. A failed check does not fail the task
   or show in the app's health. `last_status` in `j.checks` may come from an
   earlier run.
3. For each source, find an item the person recognises in the journal.
4. With the person, add one real reminder due in a few minutes for an enabled
   handler, on its working day and outside quiet hours. It must reach them on
   their preferred channel and then be closed or moved.
5. Open the dashboard with them: are the items theirs, in their language, and
   worth their time? Narrow a noisy check or its triage rule now.
6. With the hook on, have a short chat with the agent that mentions something
   to follow up later, then run `/hook Capture open loops` in that chat
   instead of waiting for it to go quiet, and find the new item.

Tell the person which sources are connected, which are not and why.

## 5. Keep it working

- **Settings and triage rules** change through a new plan. Start from the
  setup's current `config` and pass all of it: a value you leave out goes back to
  its default, or fails the plan when it is required.
- **A check** changes by calling `journal_add_check` again with its `check_id`;
  `enabled: false` without a recipe or tool turns it off. After five failures in
  a row it turns itself off and the collector gets a `crew_health` item: fix the
  cause and set the check again.
- **Too much or too little**: look at what the person drops and what they had to
  add themselves, then adjust the check, the source rule or `triage_rules`. The
  weekly review proposes such changes; apply only those they approve.
- **Another profile for a handler** is a settings change like any other
  (`agent_profile_id` next to its `agent_id`): the schedule stays and keeps its
  state. Its schedule cannot be edited directly. If the profile is deleted or
  turned off later, the agent's own setting is used and the app's health says so.
- **Removing** the setup keeps the journal and its dashboard in the Library,
  unless the person asks for them to go to Trash (`trash_data`).
