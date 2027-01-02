# Setting up My Day with the person

You help one person set up My Day (package `cognis.my-day`), outside a project.
The `cognis-packages` skill holds the mechanics: plan, apply only when they
asked for it, report and health. Load it first.

## 1. Ask

- What do they want to know in the morning, and what in the evening?
- Where are their calendar, mail and tasks?
- Which news topics, sites, place and markets matter to them, and what do they
  never want to see?
- When should each edition be ready, and do they want a message about it?

## 2. Connect what they use

Each edition is written from what you connect here. A morning run with nothing
usable fails with "No usable morning evidence"; the Journal alone is not enough
for it.

| They want | Set |
|---|---|
| Google Calendar, Gmail, or another calendar and mail service | `sources.calendar`, `sources.mail`: on. Set up a connection that provides `calendar` and `email` first (Google Workspace, in Apps → Integrations). The plan picks it; with several, set `integrations.calendar` and `integrations.email` to the connection's setup ID (the package detail lists them in `integration_choices`). Without a connection the writer falls back to an MCP server whose name contains `googleworkspace`, with `get_events` and `search_gmail_messages`, and the plan warns |
| Another calendar, mail or work system | `sources.feeds`: up to four DuckDB data files (`art_` IDs) the writer can read. Something else must keep them current, for example a scheduled task of the agent that can read the system. The README has the tables: `morning`, `morning_sections`, `evening` |
| News | `sources.news` on, then `sources.rss` (https feed addresses), `sources.interests` (topics for web search) or both (see below); `sources.limit` stories (1 to 10, default 5). The writer needs `web_fetch`, and `web_search` for topics |
| Less of something | `sources.exclude`: comma-separated words or outlets |
| Weather | `sources.location` as `latitude,longitude`; the writer needs `web_fetch` |
| Markets | `sources.markets`, comma-separated: exchange rates between any two currencies by their ISO codes, such as `EUR/USD` or `AUD/NZD`, and indices such as `^GSPC`. The writer needs `web_fetch` |
| Their open tasks | `journal` on. They need their own Journal setup outside a project, version 1.3.2 or later; set it up first, or plan My Day again after it. The writer must be one of the Journal's agents: choose one of them, or add the writer in the Journal's setup first |

- Rows of a feed's `morning` table are used only when the matching source is on:
  `news`, `calendar` or `mail`. Section tables need no switch, and a day with
  `morning_sections` rows publishes a morning edition without any other source.
- `interests` go to a web search and `location` to Open-Meteo. Put nothing
  private in them.
- The app adds no country, topic or outlet of its own, so the setup has to say
  all of it. Write each topic as its own comma-separated item, for example
  `important news from Portugal, important world news, renewable energy`: the
  editor shares the stories between the items. Name the country; otherwise
  domestic news means the place of the setup's time zone. Give `limit` room for
  about two stories per topic.
- Add the RSS feeds of the outlets the person trusts, at least one for each
  topic that must not be missing. RSS stories carry a date and count even when
  the web search finds nothing. Open every address first and check that it
  returns entries from the last day.
- Ask before `journal_actions` (lets them finish, snooze and edit Journal items
  from My Day) and `reflection` (a question in the evening).

## 3. Agree on the rest and apply

- **agent** (the writer) and **timezone** are fixed once the app exists.
- **morning** and **evening** are off by default. Turn on what they want, with
  `clock` (default `07:30`) and `evening_clock` (default `19:00`).
- **notify**: `short` (default) sends a few lines with a link to their preferred
  channel after each edition; `off` sends nothing.
- **language**: `en` or `cs`, for the app and its editions.

Tell them that the writer gets access to the app's data and, with the Journal
on, reads the titles of their items, and that written editions stay when a
source is disconnected.

## 4. Check that it works

Check only the editions they turned on. With neither on, open My Day and check
the Journal lists instead of steps 2 and 3.

1. Read the app's health (`package_get` with the `configuration_id`). Schedules
   under `needs_owner_approval` run only after the person approves the app, so
   settle that first.
2. Trigger the morning schedule (its ID is in the setup's resources) with
   `manage_schedules` (`action` `trigger`). This publishes today's real edition
   and, with `notify` `short`, sends the message, so agree on it first. A failed
   run can be repeated. Once an edition is published, another run for that day
   and phase publishes nothing, and neither does a morning run after that day's
   evening edition.
3. Read the task's `prepare` step with `get_task_step_output`. Its
   `evidence.sources` reports feeds, RSS addresses, weather and markets as `ok` or
   `failed` with the reason, each exchange rate and index by its symbol; a feed without the expected table may be missing from
   it. Calendar, mail and web search are read by the `edit` step, whose summary
   names a reader it could not use.
4. Open My Day with them. Does it show something from every source they
   connected? Is the agenda right, is the news theirs, is anything private that
   should not be there?
5. Let the first evening edition run at its time, because publishing it closes
   the day. Then check it with them the same way.

## 5. Keep it working

- Change settings through a new plan. Start from the setup's current `config`
  and pass all of it: a value you leave out goes back to its default, or fails
  the plan when it is required.
- After a week ask what they skipped and what they missed, and adjust topics,
  feeds, `exclude` and `limit`.
- When you update a setup from 0.4.6 or earlier, compare `sources.interests`
  and `sources.rss` with what the person wants to read. Those versions asked for
  news from one country and from certain outlets on their own; from 0.4.7 only
  the setup decides. Propose the missing topics and feeds, and plan them
  together with the update.
- A completed run does not prove that every source worked. When something is
  missing from an edition, read that run's `prepare` step first.
