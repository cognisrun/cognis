# Changelog

## [0.5.0] - 2027-01-01

### Added

- Calendar and email come from your connections: when you have one connection that provides a calendar or email (for example Google Workspace), My Day uses it; with several you choose one in the settings. Setups without such a connection keep reading through a `googleworkspace` server as before.

## [0.4.9] - 2026-12-30

### Fixed

- Weather, exchange rates and indices work again with executors that name the fetch backend at the top of a page.
- A busy executor no longer costs you the news: each article gets up to 45 seconds instead of 12, within a fixed total for all stories. A story that cannot be verified is left out and no longer stops the edition.
- When no story can be verified, the edition still appears with its decision, calendar, mail and facts. The app and the short message then say that the news is missing. A morning with nothing else to show still fails.

## [0.4.8] - 2026-12-27

### Changed

- New Store pictures that show the app as it looks now.

## [0.4.7] - 2026-12-27

What the news covers now comes only from your setup: topics, RSS feeds, exclusions, story limit, language and time zone. Earlier versions also asked for Czech and world news and named a few outlets. If you relied on that, name those topics in the news topics and add the feeds of the outlets you want; topics and feeds you already set keep working. The topics field takes up to 300 characters.

Exchange rates work for any two currencies, such as EUR/USD or AUD/NZD. A pair without a quote is named in the run's evidence.

A feed with only morning sections publishes a morning edition; before, the run failed at its last step. A story from your RSS feeds is no longer dropped when its page shows no date.

## [0.4.6] - 2026-12-25

An evening summary that mentions a date such as "3. 1." or an abbreviation no longer stops the evening edition. My Day no longer counts sentences by their periods; it checks that the summary is plain text of up to 500 characters.

## [0.4.5] - 2026-12-24

A calendar entry that spans several days, such as a holiday that started yesterday, no longer stops the edition. It shows as all day on each day it still covers.

## [0.4.4] - 2026-12-21

The short morning and evening message now links to My Day as a tappable app link instead of a bare path. In chat it shows as an app chip; on a messaging channel it becomes the full address.

## [0.4.3] - 2026-12-18

My Day tells the dashboard what your day looks like. Each published edition sets one short line, such as "Evening · tomorrow 07:00 parcel" or "Morning · 3 on you · 15:15 appointment", which the dashboard shows under the app and in the greeting.

## [0.4.2] - 2026-12-17

Large editions publish too. A morning or evening edition with many feed sections, calendar entries, mail actions and Journal items could still fail at the last step because the written edition was sent along with the publishing step. The edition and what it is checked against now reach that step through the app's ledger.

## [0.4.1] - 2026-12-17

A morning edition with news publishes again. Publishing failed before it started because the edition and all prepared news were sent in one call that was too large to check; publishing now reads the prepared stories it needs from the app's data.

## [0.4.0] - 2026-12-16

With "Allow Journal edits", the overview shows what is on you, what to decide and what you wait for as items you act on in place, the same as on the Tasks page and in the Journal: Done, Snooze, Edit, Decide, Hand to agent and Drop, with details, notes, where it came from and its history. Add something in one line from "On you". Done, Snooze and Drop can be undone from the bar that follows, from "What I did" folded at the end of the overview, or from the full list on the Tasks page. Without Journal edits the same lists show, read only. Snoozed items wait in the Journal until their time.

The overview keeps these lists short: the first five on you, three to decide and three you wait for, each with "Show all" for the rest; the Tasks page lists everything. "Moves to tomorrow" shows an item due today without a time as "Today", not "Today · 00:00".

## [0.3.9] - 2026-12-16

The short message after a published edition is sent again. The check that decides whether to send it failed the task right after publishing.

## [0.3.8] - 2026-12-15

My Day follows the day: the overview leads with the morning edition, then what comes next, then the evening recap, and the header colour and a small sun or moon follow local sunrise and sunset. Past days show a neutral archive and future days a plan. The evening edition reads your calendar and mail next to the Journal, keeps what was done, what moves to tomorrow and tomorrow's agenda, and shows sections from your own data feeds.

After each published edition a short message with a link to My Day goes to your preferred channel (turn it off with **Message after each edition**). The overdue, today, on you and waiting counts come from the Journal, so both apps show the same numbers (needs Journal 1.3.2). Moving to another day no longer offers to save it as a default. News ages count from now, stories without a picture are smaller text cards, and the calendar shows all-day events as "All day", dims past events and uses larger text on phones.

## [0.3.7] - 2026-12-15

New morning editions show publisher names and topic labels. Printed briefs use readable summaries instead of raw data columns.

## [0.3.6] - 2026-12-15

See local deadlines, decisions, waiting times and the next appointments on the overview. News has localized headlines and a fallback tile. The evening tab appears after publication.

## [0.3.5] - 2026-12-15

Balance news across your interests and verify missing publication times on the publisher's page.

## [0.3.4] - 2026-12-15

Browse the brief, news, tasks, agenda and evening recap separately. Live Journal counts no longer wait for the edition. Weather and market quotes stay separate from the decision.

## [0.3.3] - 2026-12-15

Publish calendar notes alongside fetched events, retain all-day entries and reject malformed selections before committing.

## [0.3.2] - 2026-12-15

Morning editions read RSS and Atom feeds, weather, market quotes, public
news topics and enabled Google Workspace readers. Review and apply the
new workflow to update an existing setup.

## [0.3.1] - 2026-12-15

Choose the time of the evening summary. It still defaults to 19:00.

## [0.3.0] - 2026-12-15

Read morning and evening editions in one personal dashboard, follow live
Journal tasks and save an optional evening reflection.
