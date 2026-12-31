# Changelog

## [0.2.45] - 2026-12-30

### Fixed
- A full sweep no longer loses its result when a quick sweep saves at the same moment. The merge, the proposed links and promises, the judgements, the record of what was done and the recaps are saved again until they land, up to ten more times, which outlasts a quick sweep. Program and feed sources keep what they read in the same way. Any other error still stops the sweep as before.

## [0.2.44] - 2026-12-29

### Fixed
- A sweep no longer waits for hours when the agent's model is unavailable, for example at a usage limit. It goes on without the work that needs the agent after at most 5 minutes, so program and feed sources are still read on time. Skill sources, the curation and the recap are due again in a later sweep; links and promises are proposed from a conversation when it changes next. When this happens in the morning sweep, that day's full read of the skill sources is left out.

## [0.2.43] - 2026-12-29

### Added
- The board has a chat: ask about your work, or say what to change, for example "snooze these two until Monday and mark that one as done". It does what you can do with the board's buttons, and you undo a change the same way. Applying a proposal and acting in a connected source stay with you.
- As the board's owner you can also have the chat start and follow agent work, for example "have the three oldest review requests reviewed and tell me the result". It tells you when that work ends. Approvals stay with you.

### Changed
- A tap on agent work opens the card of its item, with the item's buttons, notes and history: on the Agents page, and on Today under Results to read and the agents' live work.
- Agent work that is over reads "Finished", "Failed" or "Stopped". "Done" is only what you say about an item.

### Fixed
- You can keep talking to an agent about work that has finished, also work from before this update. Follow-ups were refused as soon as the first answer had arrived.
- A meeting that was already processed is not processed again from a page that is out of date.

## [0.2.42] - 2026-12-28

### Fixed
- The Recap page and the update of a board no longer fail when a recap was written before its period ended, for example Friday's recap opened on Monday, or this week's a day later. "What was recorded" lists every fact once, and the numbers and what was read cover the period as it is now.

## [0.2.41] - 2026-12-28

### Added
- A profile for quick reads and one for full reads of the sources, both optional. A cheaper profile can collect while the agent keeps its own setting for judging the items and for the recap.

### Changed
- A source the agent reads with a skill can be read at any interval during working hours, for example hourly; 30 minutes stays the shortest. Before, one set to more than 30 minutes was read only by the morning sweep, so such a source is now read more often than before: raise its interval if you do not want that.
- Reading and judging cost less per run: the agent gets only the tools it usually needs at once and finds every other tool by searching.
- The setup guide says what a full read covers, whose move an item is, what happens to someone else's change without an open review request, and which page limit counts.

### Fixed
- A full read that misses many open items of a source at once closes none of them. They stay open, the source says that the read looks incomplete, and they close when the next full read does not find them either.
- A read of several pages starts again from its first page when you change what the source reads before it is done. Before, it mixed both, which could close open items.
- A sweep that stopped before it read a source, for example because the computer it runs on went offline, no longer counts as a read. The source is due again soon, with growing pauses of at most 30 minutes.
- A source that was not read for three times its interval, at least 30 minutes, says "Not read since …" on the Overview and on Sources, and the app's health shows a warning. Nights, weekends outside the working hours and clock changes do not count. Only a read clears it, or taking the source out of the setup. Nothing closes because a source could not be read.
- One failed read no longer dims a source that the next quick sweep reads again.
- The history of an item no longer shows internal codes, also in entries written by earlier versions. An entry about a change without a name for it is left out.

## [0.2.40] - 2026-12-27

### Added
- **Something else…** on every item: tell an agent in your own words what to do, for example to reply for you and remind you next week. It can change the board for you too, and what it did shows in the item and under Agents.
- A reminder brings an item back at its time, also when its source has closed it.

## [0.2.39] - 2026-12-27

### Changed
- A finished piece of agent work opens from anywhere on its row: the whole result first, what was asked, and one button to its conversation or task. When only the shortened record is left, it says so.
- Results to read and Agents name their button **Seen**. The circle looked like finishing the item.
- The preview of a result ends at a word.
- An item's history says in words what changed, and leaves out reads that changed nothing.
- A source shows its name where its key is only a code, such as a message ID.

### Fixed
- Sweeps, Drop and other actions of the board itself no longer count as agent work, also in an app that has not updated itself yet.

## [0.2.38] - 2026-12-27

### Changed
- The app page in the Store has pictures of the board and a description in plain words.

## [0.2.37] - 2026-12-27

### Removed
- Sending a note as a comment to the item's source, with everything that belonged to it: the choice at the field, the verb `comment` as the board's own, `last_comment_ref`, and the check for the board's own comments. Comments written in 0.2.34 or 0.2.35, sent or not, stay as private notes. If a source lists `comment` in its `actions` only for this, remove it there.

### Changed
- The note field says who can read notes and that the data file keeps edited and deleted ones.
- An action outside the board that holds a private note is also refused when it is applied, for a note newer than the proposal. Actions that stay on the board are not checked.

## [0.2.36] - 2026-12-27

### Changed
- Preparing a sweep's curation, the slowest data step, takes about a fifth less time.

## [0.2.35] - 2026-12-27

### Changed
- Work you add by hand is yours: it shows under My items. Open items you added earlier without an owner get you as their owner once.
- The recap includes open work you added by hand and open items of a source you removed, when no chat is linked to them.
- The recap gives measured values their day, says what an agent's investigation found, and names topics after the period's own work. Recaps you have not edited are written again.

### Fixed
- Items of a removed source say that they are no longer read.
- The recap no longer calls a problem fixed when only its cause was found, and an earlier period no longer tells what happened after it.

## [0.2.34] - 2026-12-27

### Added
- Notes on items, in the item's detail. A private note stays on the board: everyone in its project can read it, the search finds it, and an agent that works on the item gets it as the person's note.
- The same field sends a comment to the item's source, for sources that list the verb `comment` in their `actions` (`setup.md`, "Notes and comments"). It goes out only when the person presses Send, and the board does not show it as news when it reads the source again.
- `last_comment_ref` on a collected row: the last comment's own link or ID, so the board recognizes its own comment.

### Changed
- The `note` action with a `key` adds a private note to that item instead of a line in the activity log.
- A board can no longer be saved as a live app, because that file would hold the private notes. PDF and text exports, public links and people outside the project get the board without notes.

## [0.2.33] - 2026-12-27

### Added
- **Agents**: every piece of agent work on an item, newest first, with its result, also when the item closed, merged or left the board. Running and waiting work is on top; the search reads the results. A row opens the whole result and its conversation.
- **Results to read** on Today: a result that asks for something or names a deadline stays under Needs you after its item closed, until you mark it as seen.
- **Your own quick filters**: Save as quick filter in the Filter panel keeps the current filter and search under a name, on every device. An agent can add one for you.

### Changed
- Filters are one row: search, quick filters for the kinds with the most items, and one Filter button with everything else. What is active shows as a chip you can remove.
- The Board shows more cards: a low header, no heading over a single area, shorter cards. An action shows when you point at a card, and is in its menu.
- Today opens on Work board, no longer on Your day.
- Agents now lists only work on items, not sweeps and other work of the board itself.
- Add work is in Today's search row, so a phone shows it at once instead of under every list.
- Sources names kinds in words, gives a source without a picture its own icon tile, and lists every open item, 25 at first.

### Fixed
- The whole board uses the setup's language. Filters, menus and shortcuts followed the browser's language.

## [0.2.32] - 2026-12-27

### Fixed
- Approved board actions run again: adding work, updating, linking and planning items, promises and watches failed on every board that had items. Actions approved earlier run once after the update.
- One incomplete or repeated action no longer stops the others: the same link added twice is refused with a reason, and a link without a kind takes its item's.
- Work a person added with a link stays open when its source no longer has it, as other hand-entered items do. It closes when the person closes it or the source reports it finished.
- An approved action the board could not carry out for 20 minutes says so instead of "running".

## [0.2.31] - 2026-12-27

### Added
- What the person did in a channel or another shared room counts in the recap however few people are in it. Name those rooms in `sources[].activity.spaces` (each also in `parts`); a row then gives `space` instead of `members`, and an agent's own record can too. Anything not named there is still judged as a chat.
- `milestone` on a collected act: the source marks it as a milestone, an epic or a release. The recap tells those first.

### Changed
- The recap says "we" for work done under your account whose performer is not known, instead of reading like a changelog. "I" and an agent's name still need a fact of that performer.
- The writer gets the facts in order of importance: milestones and large pieces of work, finished work with several facts, single changes. A month may have 8 outcomes and 220 words, and the opening sentence no longer repeats the first topic.
- An agent's run is told with the first sentence of its result. Lines stronger than their facts, or that name no change, are dropped. The board itself says when nothing was recorded on a working day.
- Recaps you have not edited and that are still recent are written again.
- Meetings of two people count unless they are marked private. The collector's instructions and `setup.md` say that mail to one person counts, that approving is `reviewed`, that `finished` is the person's own work landing whoever pressed the button, and that a short remark that led to nothing gets no row.

## [0.2.30] - 2026-12-26

### Changed
- The recap uses a source only when its setting says `conversations: false`, or for acts from conversations of three or more people. Set it on every source without chats; until then the recap leaves that source out. `sources[].activity.conversations` is gone.
- The recap is written in English or Czech.
- How much was recorded shows only what there was.

### Fixed
- Nothing from a one-to-one chat reaches the recap by another way: an agent's own record, an approval, an agent run or an item of the board. Refusals and the log no longer quote text.
- A recap line in the first person, or naming an agent, needs a fact of theirs in every section, also without a pronoun and in its topic. Wording that something did not happen needs an open item whose source was read completely.
- An agent's work told by the source and by its run counts once. A part added to a source's activity later makes its earlier days incomplete.

## [0.2.29] - 2026-12-26

### Added
- A setup guide for agents, the skill `cognis-work-board`: what to ask the person, how to look at the sources, how to write and try a collector for each, and how to check the first full sweep.

### Changed
- `setup.md` is the reference of the settings only. It is in tables and short sections, says what each setting does today and no longer carries notes for old versions.

## [0.2.28] - 2026-12-26

### Changed
- On a phone the Board opens on the first column after Backlog, and remembers the column you left it at. Backlog is one swipe to the left.
- On a phone a closed group on Areas is one compact line. Its actions are in its menu (tap ⋯ or swipe left) and as buttons once the group is open.
- A group says for a day what became of the last action you started on it: done, or failed and why.

### Fixed
- A group button acts only on the group you saw. When an alert joined, resolved or moved since the page loaded, or the action already ran, the board asks you to check the group first. An action is offered only when every member takes it, and an alert that closes after you asked is left out.
- Today follows an area's `today` setting: `high_collapsed` shows only what is urgent there and `none` shows nothing. What you gave a priority, a place or a day stays.
- Areas shows "‹ Back" only when you came by a link, not after tapping its tab.

## [0.2.27] - 2026-12-26

### Added
- **Areas**: one page for every area of the board. Its title is the area menu with what is open in each; the board remembers the last one on each device. The list keeps the area's own lanes and order and has the same rows, actions and filters as Today.
- Signals of an area with `group_by` show as groups with their worst severity and longest firing time. Where the source offers it (`sources[].actions`), a group has buttons such as Acknowledge and Silence; the board agent then does it in the source for the whole group. A signal that resolved and fired again at least twice in a day sorts last and says it is flapping.
- Areas open from Today's signal and "more" groups, from Spotlight and from a link. Today's "All sources read" line opens Sources.

### Fixed
- A source can list the actions it offers (`sources[].actions`); a setup with one could not be applied.

### Changed
- Sources is the last page. Any number of areas can have `presentation: page`: they lead the area menu.

## [0.2.26] - 2026-12-26

### Added
- Reopen an item a sweep closed because it left its source or expired (Resolved since yesterday on Today), with undo. A reopened item stays open until you act on it or its source reports it finished; if the source has it again, the normal rules apply.

### Fixed
- A sweep no longer closes an item you entered by hand because its source does not have it. The item stays in its lane and shows "Not found in its source". Such items an earlier sweep closed are reopened once, except those you marked done or dropped.
- Updates that left their source or expired no longer count as new, and Today no longer lists them as resolved.

## [0.2.25] - 2026-12-26

### Changed
- The Board follows the stage your project board gives an item even when it is old; the Stuck badge says how long it has been idle.
- On a phone the search and a Filters button share one row, and the filters open when you tap it. On a wider screen Show sits in the same row as the other filters.
- While you search or filter, the Board shows only columns with a match.

### Fixed
- Work idle past the cleanup age now sits in Backlog whoever it waits on. Work waiting on someone else or only watched stayed in In progress or In review for months. Items due within two days and those you gave a priority or a place stay where they are.
- A Board card says how long it has been idle once.
- Moving a finished card to another column reopens it. It used to jump back to Done.

## [0.2.24] - 2026-12-26

### Added
- **Recap**: what you did yesterday (or since the last working day), last week and last month, short enough to read aloud and ready to copy. It is written after the morning sweep's curation from recorded facts; each sentence opens to its evidence, and one that claims more than its facts is left out. You can reword or leave out a line, and ask about your past work.
- Sources can report what you did (`sources[].activity`); what a collector must return is in setup.md, Recap. Work done under your account by someone the source cannot name is recorded as such, never guessed. One-to-one chats, conversations of two or fewer people and private events are not stored.
- Agents that work for you can record what they did in the board's data (`recap.agents`).

### Changed
- The morning's full sweep runs at 08:30 by default (`morning_sweep`).
- Sweeps, the log and your recent actions moved from the Activity page to the end of Sources.

## [0.2.23] - 2026-12-26

### Fixed
- An item merged into another as the same work comes back when that other item is no longer in its source and nobody finished it (a renamed heading or a moved note), and is judged again so it can merge into what replaced it. Two items merged into each other no longer both disappear, and two such updates are one story: the later judgement decides which one stays. One case remains: an item you marked Done that reopens and then leaves its source before the board judged it again keeps its duplicates hidden until they change.

## [0.2.22] - 2026-12-26

### Added
- Filters and search on Today, Board and Sources: area, source, kind, owner, waiting on, state or stage, priority, labels and freshness, and a search over titles, summaries, keys, links and people. Your filters are remembered per page on each device. Press / to search; on a phone use the search button.
- Items of the open board show up in Spotlight (⌘K).

## [0.2.21] - 2026-12-26

### Added
- The engineering preset labels a change whose check runs cannot be read as **CI unreadable** (in progress, Watch).

### Changed
- Each merge prunes its ledger's history: a quick sweep that changed nothing goes once a newer sweep read each of its sources completely, a one-item refresh that changed nothing after a day, and log rows of empty sweeps after a day and of sweeps, changes, gaps and judgements after 30 days. Full sweeps, failed reads, the last complete read of each source and anything an item, judgement or request names stay.
- A preset's kinds are stored as several settings rows, so no settings value comes near the size limit of a data read.
- A plan whose sweep merge could not be tried on a copy of the data in time (a busy host) notes that on the data's step instead of warning; a merge that fails is still a warning.
- The curation must say how much each update matters (its priority sizes the story on the Updates page); a judgement of an update without it is not applied.

### Fixed
- A sweep's merge no longer runs into the time limit of a write: it works out the vocabulary and the staged rows once instead of in every statement, and the check after each write takes half the time. On a board of 120 items a merge takes less than half as long as before.

## [0.2.20] - 2026-12-26

### Changed
- The Board puts work in the column its project board gives it, also under the board's own names for a stage (Todo, Doing, Review and the like). The preset's mapping is used only when the source has no board status.
- A new Backlog column holds old work so it no longer looks active: what Today files under cleanup, work idle past the cleanup age, and drafts or changes with conflicts idle more than 30 days. Moving a card yourself still wins.

### Fixed
- Agents and shared copies that read the board as text see it as of now, not as of its last update.

## [0.2.19] - 2026-12-26

### Fixed
- People show by the name their source gives instead of their login, when the collector reads it.
- Waiting rows no longer tell you to follow up with yourself when the item waits on one of your own IDs.
- The Sources page lists the 25 most recent items (of the chosen source) under each source's summary, and Activity the last 20 sweeps that changed something or had a gap and the last 40 log entries, so the shared and printed board stays small.
- The printed and shared board embeds each source's image once, however many rows show it, so a large board no longer fails to print.
- A sweep whose refresh of the board view fails still links conversations and curates; the next check refreshes the view.

## [0.2.18] - 2026-12-26

### Fixed
- Attributes a skill collects (such as a change's CI state or its project-board status) are stored on known items too, also when the collector quoted the object or dated its check ahead; a changed CI or board status counts as a change. Sweep health names rows whose attributes could not be stored (`attrs_dropped`).
- A complete read of a source closes its open items it no longer has, as "No longer in source" (a paged read counts all its pages); an item that comes back reopens. A source whose read covers only recent messages can keep its items with `retire_unseen: false`. Updates close as expired after `curation.update_expire_days` (default 7).
- An item the curation merged into another one, such as a note whose heading was renamed, no longer shows a second time on the Board page.

## [0.2.17] - 2026-12-26

### Fixed
- A sweep stores what the pages show in its own step after the merge and after the curation, so a merge on a large board stays well within the time a write may take. If a sweep stops between them, the next check (within 5 minutes) catches up.
- Proposals and proposed actions come after your work on Today, without their IDs or codes.
- The shared and exported board no longer shows an empty Agents now heading.

## [0.2.16] - 2026-12-26

### Changed
- Pages open with a fraction of the memory: each write (a sweep, the curation, your actions) stores what Today and the Board show, and pages read that instead of computing it. The Board page needs about 70 MB instead of 350 MB on a board of 120 items.
- What changes with time alone (a snooze ending, a signal's day, a deferral, a new day) shows within 5 minutes: the sweep's check refreshes the stored view then, without running the board agent. A settings change shows within 5 minutes too.

## [0.2.15] - 2026-12-26

### Fixed
- The Board page opens on real boards: it reads its work once instead of four times and stays well within the memory a board query may use, so updating to this release no longer fails on the board document.

## [0.2.14] - 2026-12-26

### Added
- Drag an item to Top 3 today, Next up or More (or use **Move**) to put it there; it stays ahead of what the curation placed, and undo puts back where it was.
- Sources read by a skill (such as mail or chat) read at most `pages` pages per sweep (default 10). With more left, what was read merges, the source shows as partial, and the next sweep continues where it stopped with the same starting time.
- A full read notes in sweep health (`last_activity_missing`) which source gives open items no last-activity time; the Sources and Sweeps tables show it.
- Your own item whose status stays `unknown` (its evidence could not be read, such as a change whose check runs cannot be read) needs you after `curation.request_reviewer_after_days` working days without activity, with the reason Status unreadable, instead of staying in Watch.

### Changed
- An area's collapsed signal line links to that area's page when the board has one.
- Of several items linked to one Journal item only one shows: the one you touched, else the latest.
- The first full sweep after evidence besides an item's sources changed judges the item again: your snooze, a Journal link or Tracked for that item, new `curation.criteria` or `curation.evidence` for every open item. Until then the earlier judgement still shows. After this update every open item is judged once again.

## [0.2.13] - 2026-12-26

### Added
- Board page: your work as a board with Inbox, Ready, In progress, In review and Done columns and a lane per area. A card shows how long it has been idle (stuck after 30 days), its status and its linked change. Show My items, what moved since yesterday, new work without an owner or everything. Drag a card or use Move to… to put it in another column; it stays there until it changes in its source, and a project board's own status wins over the default.
- Updates page: what happened, apart from your work. Important stories as cards sized by importance, with an image captured once; a narrow feed of the rest beside them; several merges of one place as one story. Shows how many are new since you last looked, and Mark as seen.
- The `update` family with merged changes, releases, closed issues, deploys, signals resolved overnight, team posts, mentions and announcements, collected only from other people. Updates never become work on Today.

## [0.2.12] - 2026-12-26

### Fixed
- A seed staged under the ID of a sweep that already merged is refused (`staged_sweep_merged`, and **Sweep now** says so) instead of reopening that sweep and overwriting what it recorded.
- A sweep request written into the ledger by hand that is not well formed is dropped and logged as a check (`request_invalid`, or `request_sweep_merged` for a seed of a merged sweep); quick sweeps run as if there were none.

### Changed
- Reviewing an update now also tries a sweep's merge on a copy of the board's data, so an update that would stop sweeps shows as a warning before it is applied; so does a merge that could not be tried to its end.

## [0.2.11] - 2026-12-26

### Fixed
- Your day puts the first decision on its own line in bold, with the counts and what was read as a quiet line below it.
- Empty sections, proposals and an idle Agents now show nothing, so Top 3 today is on the first screen of a phone; Add work moves to the side rail.
- Requests and Resolved since yesterday come before Everything else; Your work holds what you move next, your waiting items are under Everything else.
- Every row says how long it has been quiet the same way (`3 d idle`).
- The printed and shared board shows the services' icons, the verbs each row offers, and each group of Everything else (Waiting, Deferred, Watch, Cleanup) as a line that opens in place.

## [0.2.10] - 2026-12-25

### Fixed
- A sweep that stopped before its merge and was closed later no longer counts as a failed read: the board no longer dims every row as "source unavailable" after a good full sweep. Such sweeps are marked `abandoned`, and source health orders reads by when they started.

## [0.2.9] - 2026-12-25

### Added
- Today reads like a morning brief and opens on Your day: one interpreted line on the first decision, what else waits and which sources were not read in full, then Top 3 today, Next up, Your work (your own items, grouped by who moves next), numbered Requests, Everything else and Resolved since yesterday. Everything else is one folded line with a count per group (needs you and alerts per area, waiting, deferred, watch, cleanup) that opens in place. On a wide screen a rail shows the calendar, the agents at work and promises.
- Every row offers what can be started on it in your words: Review, Reply, Implement, Plan, Investigate, Follow up, Track or Explain, from the preset's kinds (`kinds[].verbs`). The first two are buttons on the row.
- Sources can show the service's own icon: `sources[].image` is an image file of yours; the setup saves the icon once, and the board never loads images from the web. The Sources page lists each source with its icon, when it was read, how often, what it covers and what it holds.

### Changed
- Rows say where an item lives and how long it has been quiet (`Code · web#300 · 3 d`) and who has it (`alice → You`); the read time shows only when a source is out. Every row has a next step: a waiting row says to follow up with whoever it waits on.
- The two-choice decision buttons are gone; starting work is the row's verbs.

## [0.2.8] - 2026-12-25

### Fixed
- After the update to 0.2.7 every sweep with staged rows failed at its merge: the ledger views are now rebuilt with the tables they read, so the next sweep merges again.
- **Sweep now** is no longer lost when the sweep it started fails before its merge: the next quick sweep runs it again, once.

## [0.2.7] - 2026-12-25

### Added
- A kind can say how a collector reads it (`evidence`) and whether the person is its `owner` or its `waiting_on` (`person_is`); collectors get that line before the kind's statuses.
- Engineering preset: review requests the person must look at again (`rereview`) and ones waiting for the author after the person asked for changes (`reviewed_waiting_author`).
- A status can mark old work (`cleanup`); the preset's old review requests now show under cleanup.
- Row action **Tracked** (with undo): an item the person already tracks elsewhere moves to watch with "Tracked in …" until it changes. A journal link, or a journal entry or todo the curation finds (`tracked_in`), counts the same; the curation also defers an item the person deferred there.

### Changed
- The summary line also counts collapsed signals and watch.
- Engineering preset: a pull request's required checks are read before its review state, so a change with failing checks is never shown as waiting for review.
- A sweep is refused when an item has its owner and waiting_on swapped, with how to fix it, so a request of the person is never shown as the person's own item or the other way round.

## [0.2.6] - 2026-12-25

### Fixed
- A full sweep no longer fails with a ledger conflict when a quick sweep commits while it runs: every ledger write of a sweep re-reads the latest ledger and applies again.
- A curation judgement of an item that changed while the curation ran is not applied; the next full sweep judges it again (logged as `curation_stale`).
- Rows staged by a sweep that failed or was abandoned are cleaned by the next sweep of the same schedule (and by any sweep after six hours).
- The coverage line no longer lists a source with a declared `scope` that was read in full; it names only sources read partly, not read yet or that could not be read. Only the rows of a source that could not be read at all are dimmed.

### Changed
- A signal reaches Today's top only with the reason `high_severity_signal`, from the curation or the escalation rule; any other signal has no priority of its own, never ranks above what needs the person and stays in its area's collapsed line, also in previews and exports.

### Added
- `signals.promote_only` (`{attribute, values}` and/or `labels`): only signals that match may ever be promoted, for example only production.

## [0.2.5] - 2026-12-25

### Added
- Deferral: the curation can defer an item until a date the item itself names (after a leave, after the holidays). It waits in a Deferred group with its date until then; setting its priority brings it back. Signals are never deferred.
- Collectors record one line on the last comment or message and whether it asks something of the person (`last_comment`, `asks_me`); the curation reads them.

### Changed
- Today's top and Next up put priority first: the person's priority, else urgent for a signal that is their move, else the curation's, then the curation's order. A signal that is the person's move competes for Today's top.
- Outside the working days in `working_hours`, Today's top and Next up keep only signals, urgent items and what is due before the next working day.
- The coverage line names only exceptions: "All 5 sources read 03:14", then any source that was partial, not read or of limited scope.
- A signal whose severity rises gets `attrs.escalated_at` (its start time stays) and comes back to Today's top for 24 hours, together with related signals of the same group.

## [0.2.4] - 2026-12-25

### Fixed
- Previews, PDF exports and other renderings outside the live viewer now show what the curation wrote: each Today's top and Next up row has its reason, why and next step, priority, kind or status icon and source icon, and the rest of the board is groups that open on tap (one line per area for signals, Waiting and Cleanup with their counts).
- The board no longer opens with a contents list.

## [0.2.3] - 2026-12-24

### Added
- Curation: after each full sweep the board agent judges the open items by the setup's `curation.criteria` (or the presets' default criteria) and gives each a verdict, a reason, why and the next step. The Overview leads with Today's top (3) and Next up (at most 7); everything else is grouped and collapsed below. Quick sweeps never call a model, and the agent can neither add items nor override the person's own priority and order.
- The `curation` setting: `criteria`, `top_n`, `next_up_max`, `stale_days`, `request_reviewer_after_days`, `cleanup_after_days` and `budget`.
- Priority: every open item has one (urgent for Today's top and new high-severity signals, high for Next up, normal for items waiting on a named person, low for watch and cleanup); the person sets their own from the row menu, the `P` key or in bulk, and it always wins.
- Reasons: an item needs the person only with a reason from a closed set (requested of me, asked me, assigned to me, my item is blocked, due, ready, decision pending, chase, high-severity signal); a status without one goes to Watch.
- Kind and status icons: presets declare an icon per kind and an icon and tint per status; sources take an `icon` (a named icon or an https image) and a `scope`.
- Collectors record when an object last changed, when someone last acted on it and who (`updated_at`, `last_activity_at`, `last_actor`). Ranking and stale detection use them; a source whose rows lack both times gets a `gap` log entry.

### Changed
- The Overview's first line summarises what to do, what is next, what waits and what is old, and how well each source was read (read, partial, in scope); the stat tiles are gone.
- Your own item waiting on nobody needs you only after `curation.request_reviewer_after_days` working days without activity (reason: chase); one waiting on a named person stays in Waiting.
- A monitoring signal reaches Next up only when it is new at high severity or tied to something you own; long-running signals show as one line per area with how long they have been firing.
- Items without activity for `curation.cleanup_after_days` collapse into one cleanup line ("N old items: rebase, close or unassign?").
- The engineering preset splits review requests into individual and team requests, marks requests others already approved and requests older than 90 days, and puts failing checks before review state.

### Fixed
- Program and feed sources keep their cadence outside working hours, and every source read keeps its items' "checked" time current, so the board no longer looks hours old in the evening.

## [0.2.2] - 2026-12-24

### Fixed
- Updating a 0.1 board no longer fails the data checks: rows a sweep staged before the update wait for the presets, keys that start with `manual:` are accepted for every source, and a hand-written sweep row whose sources are a JSON string is converted to a list.
- Removing a source's last action, or a target, fails the actions still waiting for it instead of leaving them pending forever.
- Every ledger write checks the data about twice as fast again.

### Changed
- When the data checks refuse a change, the setup shows the rule and how many rows break it.
- A plan tries a ledger update on a copy first and warns about rows that would stop it.
- A plan shows when and as which agent each new workflow runs.

## [0.2.1] - 2026-12-24

### Added
- Presets: the board knows no domain by itself. `engineering` brings code changes, review requests, reported problems, asks, monitoring signals, releases and meetings; `general` brings requests, approvals, commitments, threads, meetings, documents and notifications. A setup can add its own kinds or use no preset.
- Every kind belongs to one family (task, request, commitment, thread, meeting, signal or document). Items carry their family, area, labels, attributes, severity and group, computed at each sweep.
- Areas: the setup or the presets decide where items show; anything unmatched is in Other.
- Source actions: a source can offer verbs such as acknowledge or silence, which proposals run through `source.action`.
- A failed source transform leaves a `gap` entry in the log with the error class and line, and the setup guide shows how to test a transform on a sample first.

### Changed
- Ticket actions are now record actions (`record.create`, `record.update` with `record_key`) and the target type `tickets` is `records`. Link roles are origin, record, thread, message, signal, event, document and related.
- An item counts as changed only when its kind, status, owner, waiting on or URL changes; a reworded title or summary updates it silently.
- Updating a board waits up to two minutes for a running sweep instead of refusing.
- The ledger moves to version 4. Updating from 0.1 or 0.2.0 converts it in place and keeps the vocabulary a 0.1 board had through the engineering preset.

## [0.2.0] - 2026-12-24

### Added
- Items made of links: one piece of work can hold its pull request, ticket, threads and alerts. The sweep links new objects to existing items by URL, thread and what a pull request closes.
- Quick input: write what needs doing in a sentence or paste links, and the board proposes actions (create, link, plan, promises, watches, tickets, notes, messages, Journal) for you to apply or dismiss.
- Meetings from a calendar source: preparation before and a processing proposal after, grouped into decisions, your work, work for agents, others' promises and tickets and messages.
- Targets and authorization rules in the setup: which actions run without asking in which target. A message in your name waits for your approval on a draft you can edit unless a rule says otherwise.
- Promises and watches: what you promised and what others promised you, and a note when a watched link reaches its state.

### Changed
- The ledger moves to version 3. Updating converts it in place: every item keeps its key, lane, your state, snooze and history and gets one link.
- Pipelines can be set up already; starting them is available after the next board update.

## [0.1.3] - 2026-12-24

### Fixed
- A program source whose tool refuses unknown arguments works: the sweep passes only the `mode`, `since` and `key` the tool's schema declares.
- An item you own that waits on someone else, such as your pull request waiting for a review, stays in Waiting on others instead of Needs you.
- Agents collecting a skill source get the vocabulary with what each status means and the evidence it needs, including statuses the setup adds, and mark an item `unknown` instead of guessing.
- Rows show when they were last checked; rows of a source the last sweep could not read are dimmed and say since when it is unavailable.

### Added
- `collect.args`: fixed arguments for a program source's tool, such as a server-side filter.
- `owner_statuses`: statuses in which your own item is your move although it waits on someone.
- A lane override can carry a `definition`; every kind has the status `unknown` in Watch.

## [0.1.2] - 2026-12-24

### Added
- Work on it, Investigate and Ask on the Overview lanes, and a Record work result action that Cognis runs when such work finishes: it records the run in the ledger and adds the result to Activity. Updating keeps the ledger.

## [0.1.1] - 2026-12-24

### Fixed
- Sweeps run again: the planning step and the quick-sweep check were refused before they read any source.
- Sweep now and refreshing one item were refused when saved.
- Staged values that arrive as JSON text match their items instead of being merged as nothing.
- Items seeded or written under another fingerprint are not reported as changed by the first sweep after the update.

### Added
- `sweep_now` takes an optional seed ID, so the board agent can stage rows and have the next sweep merge them; the setup guide documents the stage and the fingerprint.
- Program sources can turn any read-only tool's result into board rows with a SQL `transform`.
- Each source has a key prefix and an optional key rule; rows with another prefix are refused.
- The setup can add or override the kind/status lanes (`lanes`) and name the person's IDs in the sources (`owners`): their items waiting on others need them.
- A note can be about the whole board, without an item.

## [0.1.0] - 2026-12-23

First release: a project board with a ledger that sweeps sources and merges them by key, the Overview, Sources and Activity pages, and done, drop, snooze, decide, note, sweep now, refresh item and Journal link actions.
