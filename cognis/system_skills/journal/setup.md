# Setting up the Journal with the person

You help the person set up the Journal (package `cognis.journal`). The
`cognis-packages` skill holds the mechanics: plan, apply only when they asked
for the setup or change, report what changed, and check the app's health. Load
it if it is not loaded; it makes the package tools available. Without it, find
the package tools with `search_tools`.

Agree on these values, in the person's words:

- **collector**: the agent that runs the checks (often their main agent), with
  its schedule (default every 30 minutes, 7:00 to 21:59).
- **handlers**: the agents that handle items, each with its working days and
  safety poll. The collector is usually one of them.
- **timezone** and **quiet hours** (default 22-7): fixed once the journal exists.
- **triage_rules**: the person's own rules for new mail, chats and tasks, for
  example which senders matter, the language of item titles, which calendar to
  use and what stays private. Write them as short, direct instructions.
- **triage_interval_minutes** (default 60): how often new mail, chats, tasks
  and calendar events wake a handler. Reminders and the person's decisions are
  handled right away.
- **review**: the optional weekly improvement review and its agent.
- **export**: the optional Markdown export and its target document.
- **language** of the dashboard (`en` or `cs`, default the person's Cognis
  language). Changing it later re-renders the dashboard.

An existing journal is adopted with `action` `adopt` and `adopt.journal` set to
its artifact ID; leave `config` out to keep everything as it is. When the plan
reports `adopt_ambiguous`, show the candidates and ask which schedule to keep.

Checks are added later with `journal_add_check`.
