# Set up Notion

This integration connects Notion's own MCP server
(`https://mcp.notion.com/mcp`). Cognis registers itself with Notion and calls
the server with the person's sign-in; the person creates nothing.

1. Configure `cognis.notion` (no settings). The plan creates the private MCP
   server `notion`.
2. The person signs in once (the setup's health line or Tools → MCP servers →
   Sign in) and chooses the pages and teamspaces Notion shares.
   - When the package detail's `sign_in.mode` is `controller_public`, Notion
     returns to Cognis directly.
   - When it is `loopback_manual` (a private instance), Notion returns to
     `http://127.0.0.1:8976/…`; the page does not load, and the person copies
     the address from the browser back into Cognis.
3. `package_check` lists the tools and calls `notion-get-self`.
   `integration_needs_authorization` means sign in again.

Apps get `docs`: search (`notion-search`), read (`notion-fetch`), create
(`notion-create-pages`) and change (`notion-update-page`). Tasks kept in a
Notion database are rows: change their status with `notion-update-page`.
