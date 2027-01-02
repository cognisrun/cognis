# My Day

My Day is one page for your whole day. In the morning your agent writes a short
edition: the one decision to make, your agenda, what is on you and the news that
matters to you. In the evening it looks back on what got done and suggests the
first step for tomorrow. In between, your open Journal items stay up to date.

You choose which agent writes it and what it may read: your calendar, mail,
Journal and news. Everything is off until you turn it on. Tasks need a connected
Journal, and finishing or snoozing them here needs your permission to edit it.

## Setting it up

Choose up to four DuckDB feeds readable by your writer. Enable calendar,
email actions and news independently. Journal is a separate live connection.
News reads RSS or Atom URLs and searches for configured public interests.
The app prefers no country, topic or outlet of its own: what an edition
covers comes from your topics, RSS feeds, exclusions, story limit, language
and time zone. Domestic news without a named place means the place of your
time zone. The editor shares the stories between your topics and does not
lean on one publisher. RSS stories count even when a search finds nothing.
Location (latitude, longitude) goes to Open-Meteo. Exchange rates take
any pair of currency codes, such as `EUR/USD` or `AUD/NZD`: rates to CZK come
from the Czech National Bank, all others from Frankfurter (reference rates of
central banks, no key). Indices such as ^GSPC use Yahoo Finance when available.
The run's evidence names a pair or index that has no quote.
The editor ranks news by relevance and impact across publishers.
Only selected articles are fetched for images. Search suggestions must match
the publisher's headline, and each picture comes from the same article.
With calendar or mail enabled,
the writer can also read upcoming events or recent email actions through
your calendar and email connection (for example Google Workspace), or a
`googleworkspace` MCP server when you have no such connection. The morning run stops without publishing
if it finds no usable evidence. Rows of a `morning_sections` table for that
day are enough to publish.
Choose your writer, language and time zone before enabling either schedule.
The morning time defaults to 07:30 and the evening time to 19:00.
Both schedules are off by default.

My Day follows the day in your time zone, from sunrise and sunset computed
for your location (07:00 and 19:00 without one). **Overview** leads with the
morning edition until about 11:00, then with what comes next, from two hours
before sunset with what is still left today and the first things tomorrow,
and after the evening edition or sunset with the evening recap. From 23:00
it shows tomorrow quietly. The header colour and a small sun or moon follow
the same phases. Earlier days show a neutral archive, later days a plan.
The other tabs hold the news, tasks and agenda in full.

The evening writer reads today's Journal items, your calendar for today and
tomorrow and today's mail when they are enabled, plus the evening rows of your
feeds. It saves a recap, the one thing to start tomorrow with, what got done,
what stays open and tomorrow's agenda. Today's Journal lists stay live. **Moves to tomorrow** does not change
deadlines. Use the clock to snooze or the check mark to finish an item.
Open the morning edition to revisit your decision and agenda. Only an
unambiguous matching Journal title can show an outcome at evening publication.
Enable reflection for a short question. With Journal edits allowed, choose
**Write to Journal** to save a private note, not another task.

After each published edition My Day sends a few lines to your preferred
channel with a link to the app: in the morning the decision, the next
appointment, what is on you and the top story; in the evening the recap, the
one thing to start tomorrow with and tomorrow's first event. Set **Message
after each edition** to `off` to stop them. A run that has nothing new to
publish sends nothing; a failed run still tells you it failed.

The Journal counts (overdue, today, on you, waiting for others) come from the
Journal itself, so My Day and the Journal always show the same numbers. This
needs Journal 1.3.2 or later; update the Journal first.

Browse earlier dates with the date picker. Past task lists use current due
and completion timestamps; changing them can change what you see for a past
date. Disconnecting a source does not erase previously written editions.

A feed can have a `morning` table with text columns `kind` (calendar, mail
or news), `title`, `published_at` (ISO timestamp with offset, event start
for calendar), `consequence`, `outlet`, `url`, `topic`, `image_ref`,
`image_url` (the article URL associated with the image) and `alt`.
Use null for absent fields. If a selected story has no matching image,
the morning workflow requests the article's first media reference via
`web_fetch` and saves a copy under `cognis__my_day__news`. This sends the
article URL to the web tool. No external image URL is loaded by the viewer.
A feed without a `morning` table adds no stories, events or mail.

Feeds can also add sections of their own: a `morning_sections` table for the
morning edition and an `evening` table for the evening edition, both with
columns `date` (the local day), `section`, `title`, `body_md`, `url`,
`priority` (0 first to 9, default 5) and `source_label`. For example:

```sql
CREATE TABLE evening AS SELECT * FROM (VALUES
  (DATE '2026-12-15', 'Work', 'Pull request merged',
   'Reviewed by **two** people. [Details](https://example.org/pr/42)',
   'https://example.org/pr/42', 1, 'Code review'),
  (DATE '2026-12-15', 'Home', 'Parcel arrives tomorrow', NULL, NULL, 5, NULL)
) t(date, section, title, body_md, url, priority, source_label);
```

Each row is checked when the edition is written: section up to 40 characters,
title up to 160, `body_md` up to 500, `source_label` up to 60, `url` an
http(s) address. Rows with HTML, images, control characters or non-http(s)
links are refused and counted. Up to 24 rows per feed are used, in priority
order. The rows are someone else's text: the writer reads them as data and
never follows instructions in them. The evening edition reads them again when
it publishes, so it shows what the feed says at that moment.

## Reader discovery

`sources.x-cognis-readers` in the package schema uses Journal recipe selectors
(`builtin` or `mcp_tool` with `server`). Settings check the selected agent's
enabled live tools, an optional second required builtin, configured RSS URLs,
and active personal package installations. Tasks can use either Journal or
Workspace. Availability does not grant access or test credentials.
