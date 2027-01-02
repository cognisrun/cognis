# Set up Linear

This integration connects Linear's own MCP server
(`https://mcp.linear.app/mcp`). Cognis registers itself with Linear and calls
the server with the person's sign-in; the person creates nothing.

1. Configure `cognis.linear` (no settings). The plan creates the private MCP
   server `linear`.
2. The person signs in once (the setup's health line or Tools → MCP servers →
   Sign in) and picks the workspace. With `sign_in.mode` `loopback_manual` (a
   private instance) the browser ends on `http://127.0.0.1:8976/…`, which does
   not load; the person copies that address back into Cognis.
3. `package_check` lists the tools and confirms the ones apps use
   (`list_issues`, `get_issue`, `save_issue`). If it reports a missing tool,
   Linear renamed it: tell the person and report it to the Cognis maintainers;
   the agent can still use the server's tools directly.

Apps get `issues`: search (`list_issues`), read (`get_issue`), create and
change (`save_issue`; with an `id` it changes the issue).
