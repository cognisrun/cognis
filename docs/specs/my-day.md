# My Day: a personal dashboard

The personal app owns one `today` Rich dashboard and a separate DuckDB
artifact. The dashboard follows the artifact lineage without a pin. Only
setup and reviewed template changes publish dashboard revisions. Both
clocks are opt-in and publish labelled synthetic data in the first slice.

## Interface check

At cca282c61 ordinary scheduled Pulse v3 documents use the schedule and
step as their revision scope. My Day does not use this path or document
follow-ups. Day navigation will reuse date_range; news rows will reuse
the news renderer with row actions. No new Pulse grammar is required.

`task.trigger.scheduled_fire_at` determines the local date. The v14 data
writer reads `source_vector`, checks the edition receipt and commits with
`expected` against that exact artifact revision. The edition row is the
receipt. A later phase wins regardless of delivery order. Re-read after
a conflict; never blindly replay an uncertain write. A cancelled task
may already have committed: reconcile the receipt on the next attempt.

Before real sources, qualify private sharing and export boundaries. Journal
will be a separate read-only binding; past dates show current records due
or completed that day, not reconstructed historical state.

## Day phases (0.3.8)

The `sky` binding computes sunrise and sunset in SQL (NOAA approximation,
zenith 90.833°) from `sources.location`, with 07:00 and 19:00 local when no
location parses or |lat| > 65°. No network call is made. It yields `phase`:
`past` and `future` for other days, then for today in this order `night`
(from 23:00, or before sunrise without a morning edition), `evening` (an
evening edition exists or the sun has set), `morning` (before 11:00), `day`
(until sunset − 2 h), else `golden`. `coming` is the day the agenda looks
ahead to. Top-level Přehled blocks select themselves with query `when`; the
other tabs are not phased.

The platform hook `metadata.viewer_identity.theme.query` returns one row:
`accent` (palette token, `#rrggbb` or `none`), optional `accent_end`
(`#rrggbb`), `band_tone` (`light`/`dark`), `celestial` (`sun`/`moon`) with
`arc` (0..1, horizon to horizon) and `refresh_at`, when the viewer evaluates
again (clamped to 1 min..6 h). The reader root then carries `--doc-accent`,
`--doc-accent-end`, `data-doc-accent` and `data-band-tone`; the band
gradient derives from them. A refused row keeps the authored accent. Past
and future days return `none`, so they render neutral.

The evening edition stores the narrative and decision on the edition row and
`evening:<receipt>` (`done`, `open`, `tomorrow`), `sections:<receipt>` and
`refused:<receipt>` in `meta`. Feed `evening` rows are re-read at publish.

## Coverage comes from the setup (0.4.7)

The editor's prompt names no country, topic or outlet. Coverage is `sources.interests`, `rss`, `exclude` and `limit`,
the language and the time zone, which also stands for "domestic" when an
interest names no place. The prompt keeps only general rules: split compound
interests, share the limit between them, and draw on several publishers. A
prepared story carries its feed's date, so publish does not require one on the
article page; a search hit must still show it there.

`sources.markets` takes any `AAA/BBB` pair. `*/CZK` reads the Czech National
Bank; other pairs, and currencies its list lacks, read
`api.frankfurter.dev/v2/rate/AAA/BBB` (central-bank reference rates, no key).
A symbol without a quote stays in `evidence.sources` as `failed: …`.

`morning_sections` rows for the day are usable evidence on their own, in
`prepare` and in `publish`, which reads them again. A morning whose only
source has no rows for the day ends as `unavailable` in `prepare`.

## Story verification (0.4.9)

Publish checks stories in the editor's order, each with up to 45 seconds, and
starts no check that could end later than 200 seconds after the program began;
the step's limit is 300. A story that is not verified, or not reached in time,
is left out. When the editor chose stories and none remain, the edition is
published with `news_missing:<receipt>` in `meta`, which the overview, the News
tab and the short message report. An edition with no other evidence still fails.

## Calendar and mail through integrations (0.5.0)

The manifest `requires` `calendar.list_events` (enabled by `sources.calendar`)
and `email.search_messages` (enabled by `sources.mail`). A bound requirement
puts the integration's tool (`integrations.<capability>.tools.<operation>`) in
the `edit` and `recap` tool overrides and its plain name in the schedules'
`vars.tools`, which the prompts name. An unbound requirement keeps the 0.4.x
readers, `mcp-server:*googleworkspace*:get_events` and
`…:search_gmail_messages`, so setups that use a self-hosted server keep working.

## Shared counts and channel message (0.3.8)

Overdue, due today, on you and waiting for others are defined once in the
Journal view `j.v_attention` (Journal 1.3.2, `schema/attention.sql`). The
Journal heading and every My Day list and pill read it; My Day adds only its
own grouping (this week, later). An item due at local midnight is a whole-day
due: overdue the next day. Snoozed items count as on you, never as overdue or
due today.

With `notify: short` (default) the publish program returns `message` only for
a committed `published` edition; the workflow routes it to a `complete` step
with `notification.mode: direct`, so it reaches the owner's preferred channel
through task delivery, exactly as written. The message is a few lines ending
with the plain `/d/<lineage dlv>?from=apps` link, which chat and channels show
as a My Day app link. `duplicate`, `stale` and `no_evidence` send nothing;
a failed run goes out as the platform failure notice.
