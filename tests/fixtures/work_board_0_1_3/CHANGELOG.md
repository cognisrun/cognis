# Changelog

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
