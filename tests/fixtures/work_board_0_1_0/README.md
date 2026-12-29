Work board gathers pull requests, review requests, issues, asks, alerts, meetings and deploys from a project's work sources into one ledger and shows them in three lanes: **Needs you**, **Waiting on others** and **Watch**.

- One agent, the board agent, reads every source. A source is collected by a skill (the agent reads it), by a read-only builtin or MCP tool called from the sweep program, or from a feed artifact of the same project with an `items` table.
- A full sweep runs on weekday mornings; quick sweeps run every few minutes in working hours for the sources that are due. Nothing runs and nothing is written when no source is due.
- Items close only when their source says so (merged, closed, answered, resolved). A source that could not be read leaves its items as they were.
- Mark an item done, drop it, snooze it, or decide what to do with an ask. Done hides an item until it changes in its source. Every action can be undone and is logged.
- The **Sources** page shows what each source holds and whether the last sweep read it; **Activity** shows sweeps, the log and your recent actions.

The board is a project app: everyone in the project sees the same board. It never creates public or email links.
