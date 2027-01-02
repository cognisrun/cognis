# Set up Google Workspace

This integration connects the person's Google account to Cognis through
Google's own MCP servers: Gmail, Calendar, Drive, Tasks and People (contacts
and profile), and on request Docs and Sheets. Cognis calls the servers itself
with the person's token, so it works with every executor (pod, Docker,
desktop) and needs no administrator.

Google requires AI agents to reach Workspace data through its MCP servers or
its CLI (Google Workspace AI Tools Addendum), so use this integration rather
than a REST wrapper or a self-hosted Workspace server.

## What the person does

The person needs their own OAuth client. It takes about two minutes on one
Google page, and only the person can do it, because it runs in their Google
account.

1. Read the package detail (`package_detail` / Apps → Google Workspace). Its
   `sign_in` says how this instance signs in:
   - `client_type: web`, `mode: controller_public`: Cognis has a public HTTPS
     address (or runs on localhost). `redirect_uri` is the address Google must
     return to.
   - `client_type: desktop`, `mode: loopback_manual`: a private instance
     without public HTTPS. Google returns to `http://127.0.0.1`; the person
     copies the address from the browser back into Cognis, or, with a desktop
     executor on the computer where they open the browser, picks it as
     **Sign in on this computer** and pastes nothing.
2. Give the person the Personal mode link with that client type:
   - Web: `https://console.cloud.google.com/auth/overview/personal?apis=ws,wsmcp,tasksmcp&clientType=web&isAgent=true`
   - Desktop: `https://console.cloud.google.com/auth/overview/personal?apis=ws,wsmcp,tasksmcp&clientType=desktop&isAgent=true`
3. On that page the person selects or creates a project, names the client,
   and, for a Web client only, adds the `redirect_uri` under **Authorized
   redirect URIs** (the setup form shows it with a copy button). **Use this
   client for an AI-powered agent** stays selected. They accept the Google API
   Services User Data Policy and click **Continue**. Google enables the APIs
   and MCP services and shows the Client ID and Client secret.
4. The person enters the Client ID in the setup form and saves the Client
   secret as a credential: ask for it with `request_credential` (kind `token`,
   for example ID `google-oauth-client`), never in chat. Then `client_secret`
   is that credential's ID.

## Plan and sign in

Configure `cognis.google-workspace` with `client_id`, `client_secret`, and
optionally `docs`, `sheets` and `sign_in_executor`. The plan creates one
private MCP server per product (`google-gmail`, `google-calendar`,
`google-drive`, `google-tasks`, `google-people`, and `google-docs`,
`google-sheets` when turned on). If the person already has a server with one
of these names, the plan says so; rename or remove theirs first.

All servers of the setup share **one sign-in**: the person signs in once and
consents to every scope at the same time. Start it from any of the servers
(Tools → MCP servers → Sign in, or the setup's health line). When the person
turns Docs or Sheets on later, they sign in once more, because the consent
then covers more scopes.

## Check

`package_check` runs a check per default server: it lists the tools and makes
one read-only call (`list_labels`, `list_calendars`, `list_recent_files`,
`list_task_lists`, `get_user_profile`). `integration_needs_authorization`
means the sign-in is missing or Google revoked it: sign in again.
`integration_check_failed` with a disabled API or MCP service means the
project lacks a service; the Personal mode page enables all of them, so
repeat it for the same project.

Sign-ins of Personal mode clients do not expire after a week. A client in an
External project whose publishing status is **Testing** does: there Google
ends refresh tokens after 7 days, and the check reports
`integration_needs_authorization` each week. Personal mode avoids this.

## Quota

Google's Standard tier allows 5,000 MCP requests a day per project and
product, which is plenty for one person.

## Apps that use it

Apps that `require` calendar, email, files, tasks or contacts pick this setup
automatically when it is the person's only one (My Day reads calendar and
mail through it). With two Google setups, set the app's `integrations` field.

## An existing self-hosted Google server

A person who already has a self-hosted Workspace MCP server (named
`googleworkspace`) can keep it; apps fall back to it when no integration
provides the capability. To move, set this integration up, run
`package_check`, update the apps, and remove the old server.
