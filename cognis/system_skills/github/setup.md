# Set up GitHub

This integration connects GitHub's own remote MCP server
(`https://api.githubcopilot.com/mcp/`) with a personal access token. Cognis
calls it itself, so it works on any instance, also a private one, and needs no
sign-in page.

## What the person does

1. Create a fine-grained personal access token at
   `https://github.com/settings/personal-access-tokens/new`: choose the
   repositories the agents may see, and the permissions they need (Issues and
   Pull requests read and write, Contents read, Metadata read). A shorter
   expiry is safer; the check tells when it ran out.
2. Save it as a credential: ask with `request_credential` (kind `token`, for
   example ID `github-token`), never in chat.

## Plan and check

Configure `cognis.github` with `token` set to the credential ID. The plan
creates the private MCP server `github`. `package_check` lists its tools and
calls `get_me`; `integration_check_failed` with an authorization error means
the token expired or lacks access: create a new one and update the credential.

## What apps get

`issues` (search, read, create, change) and `code_hosting` (who is signed in,
create an issue). Closing an issue is a change (`issue_write` with
`state: closed`).
