# Changelog

## [1.6.0] - 2026-12-31

### Changed

- The setup turns on "Capture open loops" by itself for the agents who follow up, and for other agents you add under "Other agents who capture open loops". A hook you turned off or changed for an agent stays as you set it. Removing the setup turns the hook off where the setup turned it on.

## [1.5.0] - 2026-12-31

### Added

- The Journal brings a hook, "Capture open loops". Turn it on in an agent's settings and, when a chat with that agent goes quiet, the agent writes the commitments, replies you wait for, reminders, deadlines and decisions from the chat into your Journal and updates the items the chat moved on. Without it, chats reach the Journal only when you ask.

## [1.4.4] - 2026-12-28

### Added

- Choose one of the agent's profiles for each agent who follows up, and for the weekly review. A cheaper profile can do the regular follow-up while the agent keeps its own setting everywhere else. Left empty, everything works as before.

### Changed

- Following up costs less per run: the agent gets only the tools it usually needs at once and finds every other tool by searching, instead of getting all of them each time.

## [1.4.3] - 2026-12-27

### Changed

- New Store pictures that show the app as it looks now.

## [1.4.2] - 2026-12-25

### Fixed

- Work your agent starts for a decision you made goes to your preferred channel (or where the item says to deliver it), not to the conversation the item was first written down in.

## [1.4.1] - 2026-12-17

### Fixed

- "Waiting on you" and "You wait for others" in the heading no longer count snoozed items, so the totals match the lists. A snoozed item is not on you until it wakes. My Day reads the same numbers.
- On the Activity page the empty table and the note follow the language of the Journal.

## [1.4.0] - 2026-12-16

### Changed

- Every list is a list of items you act on directly: Done, Snooze until a time you pick (later today, tomorrow, next week or a date), Edit, Decide (the options your agent offers, or your own answer), Hand to agent and Drop. Tap an item for its details, notes, where it came from and its history.
- Done, Snooze and Drop can be undone right after, from the bar at the bottom or from "What I did" on the History page. Drop no longer asks first.
- Add something in one line at the top of For you; with a time ("tomorrow at 9") it becomes a reminder. What you just added shows right under it.
- Snoozed items leave their lists until their time and wait in a Snoozed list on the overview.
- Waiting for others on the overview shows the first five, with "Show all" for the rest; the Agents page lists them all.
- Other apps that use the Journal's actions (My Day) get the same actions, in your language.

## [1.3.3] - 2026-12-16

A list shows the first 4,000 characters of a long note, ending with "…". A note longer than a dashboard value may hold made its whole list fail, and with it every update of the Journal.

## [1.3.2] - 2026-12-16

The journal defines once what needs you (`v_attention`): overdue, due today, on you and waiting for others. The heading counts and My Day read the same view, so both apps show the same numbers. An item is overdue once its time has passed (an item due at midnight the next day), and on you counts only items you act on, not notes, watches or triage.

## [1.3.1] - 2026-12-15

The collector closes schedule failure alerts when the next complete schedule check confirms recovery.

## [1.3.0] - 2026-12-14

### Changed

- The lists read as text: each item is its wrapped text with at most one marker (overdue, today, waiting for a while); tap it for the kind, dates, who added it, the details and the actions Done, Snooze and Drop.
- One list per kind (Decide, Deadlines, You promised, Reminders, Other, You wait for others, Coming up), most urgent first, with a count; empty lists are hidden. Every kind has its own icon and colour on every page.
- The Agents page and History list items the same way. History and Activity take the same period as the Garden: Today, 7 days, 30 days or Year.
- Garden: finished items are flowers and open items are weeds that grow worse with age and turn red when overdue. A legend with counts shows or hides every kind and stage, the garden grows with what it holds, and it sways gently unless your device asks for reduced motion.

### Added

- Today as the first period of the Garden, History and Activity, and the default.

## [1.2.1] - 2026-12-13

### Fixed

- Garden counts only finished work, not mail and chat triage; pick a week, month or year; a list shows what bloomed.

## [1.2.0] - 2026-12-13

### Added

- Garden: your finished items bloom into a garden.

## [1.1.0] - 2026-12-13

### Added

- Exclude mail from chosen senders or mailing lists from triage. A mail triage check added before this version needs to be added again (recipe version 2) to use the rules.
- See weekly agent activity on the dashboard: runs, runs with nothing for you, dropped items, duplicates and snoozes.
- See when each check last ran.

### Changed

- New mail, chats, tasks and calendar events wake your agents at most once per hour by default; reminders and your decisions are still handled right away.
- Events with someone from outside, travel, a payment or a document to bring get a short preparation notice two days before.

## [1.0.0] - 2026-12-11

### Added

- Track commitments, reminders, decisions, and items you are waiting for in a shared dashboard.
- Schedule agents to check the journal and follow up on due items.
