Work board gathers what needs attention from a project's work sources (requests, tasks, commitments, conversations, meetings, documents and signals) into one ledger and shows them in three lanes: **Needs you**, **Waiting on others** and **Watch**, grouped into areas.

- The board's core knows no domain. Presets bring one: `engineering` or `general`, each with its kinds, statuses, areas and source actions; a setup can add its own kinds and areas or use no preset at all.

- One agent, the board agent, reads every source. A source is collected by a skill (the agent reads it), by a read-only builtin or MCP tool called from the sweep program, or from a feed artifact of the same project with an `items` table.
- A full sweep runs on weekday mornings; quick sweeps run every few minutes in working hours for the sources that are due. Nothing runs and nothing is written when no source is due.
- Items close only when their source says so (completed, closed, answered, resolved) or no longer has them; you can reopen the latter. Items you entered by hand never close because a source does not have them. A source that could not be read leaves its items as they were.
- Mark an item done, drop it, snooze it, or decide what to do with a request. Done hides an item until it changes in its source. Every action can be undone and is logged.
- The **Areas** page shows one area at a time, chosen from its title: everything open there in the area's own order. Signals come in groups you can acknowledge or silence as a whole when their source offers it.
- The **Sources** page shows what each source holds and whether the last sweep read it; sweeps, the log and your recent actions fold at its end.
- The **Recap** page says what you did yesterday, last week and last month, in sentences you can read aloud at a standup or copy. Every sentence opens to the facts behind it. What happened under your account without a known performer is told without claiming who did it, and a source that was not read completely is named. Reword a line or leave it out; your wording stays.

The board is a project app: everyone in the project sees the same board. It never creates public or email links.
