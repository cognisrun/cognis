# Integrations

An integration connects your account at another service to Cognis once. Your
agents can then use it, and apps such as [My Day](my-day.md) read through it.
Open **Apps**, find the **Integrations** section of the Store and choose
**Connect**, or ask your agent to set one up: each integration has a setup
guide the agent follows, and a check that proves the connection works.

| Integration | What your agents get | What you need |
| --- | --- | --- |
| Google Workspace | Gmail, Calendar, Drive, Tasks and contacts; Docs and Sheets optional | Your own Google OAuth client (one Google page) |
| GitHub | Repositories, issues and pull requests | A fine-grained personal access token |
| Notion | Pages and databases you share when you sign in | Sign-in only |
| Linear | Issues and projects | Sign-in only |
| Todoist | Tasks and projects | Sign-in only |
| Telegram | Chat with one of your agents in Telegram | A bot from BotFather |

Secrets such as tokens and client secrets never go through chat. The setup
form has **New…** next to each secret field, or your agent asks you for the
value in a secure prompt. Cognis keeps it as a credential.

## Google Workspace

Cognis uses Google's own MCP servers, one per product (Gmail, Calendar, Drive,
Tasks, People, and on request Docs and Sheets). Cognis calls them itself with
your token, so it works with every kind of executor and needs no
administrator. Google requires AI agents to reach Workspace data this way (its
Workspace AI Tools Addendum).

You create the OAuth client yourself on Google's **Personal mode** page; it
creates the project, turns on the APIs and MCP services and shows the Client
ID and secret. The setup form tells you which client type to choose:

- **Web application** when Cognis has a public HTTPS address (or runs on
  localhost). The form shows the redirect URI with a copy button; add it under
  **Authorized redirect URIs**.
- **Desktop app** on a private instance. After you sign in, copy the address
  of the page your browser lands on back into Cognis, or pick the computer you
  sign in on when it runs a desktop executor.

You sign in once for all Google servers of the setup. Personal mode clients
stay signed in; a client in an External project in **Testing** status is
signed out by Google after 7 days. Google's Standard tier allows 5,000
requests a day per project and product, enough for one person.

If you already use a self-hosted Google Workspace MCP server, it keeps
working. Apps use it when no integration provides what they need.

## Notion, Linear, Todoist and GitHub

Notion, Linear and Todoist run their own MCP servers: connect, sign in, and
the integration registers itself, so you create nothing. On a private
instance you copy the browser address back after signing in, as for Google.

GitHub uses GitHub's MCP server with a fine-grained personal access token.
Choose the repositories and permissions when you create the token; nothing
calls back to Cognis, so it works on private instances too.

## Telegram

Telegram connects one of your agents to a chat. It needs a bot token from
BotFather and works everywhere. Only people you approve reach the agent.

## Home Assistant

Home Assistant has no integration package. Its MCP Server integration works
as a normal MCP server: add it under **Tools → MCP servers** with a long-lived
access token, or ask your agent to do it.

## Check and fix a connection

The integration's app page shows its health. **Check again** renews the
sign-in and lists the service's tools for each part; it never uses the service
itself. **The connection
needs you to sign in** means the sign-in is missing or expired: sign in again.
An app that uses a broken connection shows that in its own health too.
