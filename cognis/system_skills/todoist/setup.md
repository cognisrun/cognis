# Set up Todoist

This integration connects Todoist's own MCP server
(`https://ai.todoist.net/mcp`). Cognis registers itself with Todoist and calls
the server with the person's sign-in; the person creates nothing.

1. Configure `cognis.todoist` (no settings). The plan creates the private MCP
   server `todoist`.
2. The person signs in once (the setup's health line or Tools → MCP servers →
   Sign in). With `sign_in.mode` `loopback_manual` (a private instance) the
   browser ends on `http://127.0.0.1:8976/…`, which does not load; the person
   copies that address back into Cognis.
3. `package_check` lists the tools and calls `get-user-status`.
   `integration_needs_authorization` means sign in again.

Apps get `tasks`: list (`find-tasks`), create (`add-tasks`), change
(`update-tasks`) and complete (`complete-tasks`).
