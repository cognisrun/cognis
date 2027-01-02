# Settings

The `Settings` workspace is where operators configure the Cognis environment after the first login. It is the main place for providers, routing, secrets, executors, MCP servers, diagnostics, and user administration.

## Chat preparation latency

Intaris intention generation is submitted before inference without waiting for
generation to finish. Intaris tool evaluation still owns the intention barrier;
this does not bypass tool authorization or canonical event persistence.

`session.optional_recall_timeout_seconds` defaults to **0.5 seconds** for optional
per-turn memory search. A timeout cancels that search and surfaces a notice that
the turn continues without recalled memories. Core identity/instruction loading
is not subject to this optional-search budget, and explicit memory tools retain
their own timeouts. Existing database overrides are preserved.

Content-free `turn: stage completed` logs distinguish runtime resolution, core
identity preparation, optional recall, event refresh, Intaris status reads,
reasoning submission, and context delivery. CPU preparation logs separately
report queue wait and execution duration. Correlate by `turn_id`/`session_id`;
stage durations can overlap and must not be blindly summed. These server-side
timings do not measure browser paint or replace provider TTFT measurements.

`session.prior_thinking_projection_enabled` (default on) lets the first request
of a turn leave out earlier turns' thinking when it projects context.
`session.follow_up_context_replay_enabled` (default on) keeps the guidance of a
follow-up turn in conversation history, so the next turn does not rewrite the
provider prompt cache from that point.

Both write records that older versions handle incorrectly. When upgrading from
a version without these settings, no older and newer controller may process
turns at the same time, even with one replica (a rolling update overlaps old
and new pods). Either stop all controllers before starting the new version, or
turn both off for the rollout and restore your intended values once every
controller runs the new version. Once they have been used, roll back by
disabling them; do not downgrade below the version that introduced them. See
[Context management](context-management.md#rollout-and-rollback).

## Main areas

For speech-provider setup, the optional listening preference, the
`audio_narrative` route, and deliverable narration/podcasts, see
[Speech and audio](speech.md).

Depending on your role, the settings workspace can include:

- setup, Doctor and the main assistant
- providers
- routing
- web search
- secrets
- executors
- tools / MCP servers
- system diagnostics
- users
- account settings and API keys

Each section is also reachable by a clean URL so you can bookmark or link to
a specific tab:

- `/settings/setup`
- `/settings/providers`
- `/settings/routing`
- `/settings/secrets`
- `/settings/web`
- `/settings/tools`
- `/settings/executors`
- `/settings/users`
- `/settings/federation` (administrators)
- `/settings/system`
- `/settings/account`

These all land on the main settings page with the matching tab selected.
Only the selected section's data is loaded; unrelated diagnostics and registries
do not delay it. Navigation warnings apply to unsaved edits in that section,
not to values initialized when its form opens.

## Setup

**Settings → Setup** (`/settings/setup`) holds three things:

- **Main assistant**: your own agent that leads the dock and gets every "Ask … to
  fix it" request.
- **Run setup again**: the [five steps of Setup](getting-started.md#2-run-setup).
  Nothing you have is replaced.
- **Doctor**: one real call per model grade, a tool run and the browser check of
  each executor, your apps and the services. A failed check is also a
  notification that your assistant can fix.

An agent does the same through the `cognis_setup` tool: progress and choices,
the main assistant, Doctor and open system notices. It changes them only in your
own chat with it.

## Agent-operated instance management

No agent manages the instance until you turn it on, for example with **Let my
assistant manage Cognis** in Setup. That attaches the tools and skills below.
Existing agents are not silently upgraded: enable individual tools in the agent
editor and attach the corresponding skills.
An owner can also use `manage_agents` with `tools_add` to assign an individual
management tool, for example `allow_tools: ["builtin:manage_settings"]`.
The owner's root primary chat lists unassigned management tools as assignment
candidates without enabling their discovery or execution. Changing the current
agent still requires explicit user review before persistence. New agents do not
inherit management tools merely because those tools are assignable.

| Tool | Scope | Skill |
| --- | --- | --- |
| `manage_agents` | User-owned agents, profiles, sharing and bindings | `cognis-agent-manager` |
| `manage_mcp` | MCP servers, assignments and runtime capability refresh | `cognis-mcp-manager` |
| `manage_providers` | LLM provider CRUD, discovery, defaults, health and OAuth | `cognis-provider-manager` |
| `manage_routes` | Custom named inference routes and system task bindings | `cognis-route-manager` |
| `manage_settings` | Typed settings, web settings and workflow step profiles | `cognis-settings-manager` |
| `manage_executors` | Executor CRUD, defaults and reconfiguration | `cognis-executor-manager` |
| `manage_federation` | Status of federation, known instances, mode, trust, blocks and [rotation of the signing key](deployment.md#rotating-the-key) | — |
| `manage_credentials` | Every stored credential and secret, without values; see [Managing stored credentials and secrets](tools-and-skills.md#managing-stored-credentials-and-secrets) | `cognis-credential-manager` |

Management is an explicit agent opt-in, not an authorization bypass. Tools execute
only in the owner's root primary chat, not tasks, delegates, participant chats, or
project-scoped contexts. Administrator operations still require an administrator.
Another user's private providers and executors remain private even to an
administrator. Intaris, approval controls, and plan-mode restrictions remain active.

Use `search_tools` to discover a domain tool and `describe_tool` with the exact
operation name for its action-specific schema. Configuration mutations support
`preview=true`; previews validate without persisting or triggering runtime effects.
Read before writing and provide the returned `expected_updated_at` for providers,
executors, and settings, or `expected_revision` for named routes, bindings, and
workflow profiles. Conflicts require a fresh read and review, not a blind retry.

Omitted fields preserve current values. Provider/executor config objects and
collections replace rather than deep-merge. `bindings_update` patches only explicitly
supplied task types; `bindings_reset` clears only the specified task types.
Named routes use `cognis/<name>` references, distinct from their route IDs.
`resolve` uses the inference planner without generating a response.

Create providers and executors with explicit stable IDs. After an uncertain result,
read that exact ID before retrying; duplicate IDs do not overwrite resources.
Dependency conflicts never cascade or silently rewrite consumers.

Provider discovery and enrichment do not save model metadata. Provider tests may
incur inference charges and are cooldown-limited; OAuth status polling can complete
authorization. Inline credentials are rejected. Use `config.auth_config` with
`mode: secret` and `secret_name` to reference stored provider credentials, and
secure user-facing credential flows. `mode: env` is only for
[shared providers](configuring-providers.md#who-may-use-the-controllers-environment).
Executor token provisioning/rotation remains in the authenticated UI so tokens
never enter agent context.

Saving settings or executor configuration does not prove remote initialization.
Read back durable values and runtime status separately. Web setting changes validate
backend readiness and trigger cancellation-safe executor reconfiguration; disabling
an active backend restores affected defaults to direct access. Typed settings expose
their application timing. Failed hot application attempts guarded recovery without
overwriting a newer durable value. These tools do not expose arbitrary database
keys, environment editing, service restarts, secret retrieval, or user administration.

## Providers and routing

For typed usage-retention defaults, bounded previews, coverage limitations and
explicit activation, see [Usage accounting storage and retention](usage-accounting.md).

Use the provider and routing tabs to decide:

- which model backends are available
- which model should handle each task type
- whether a provider should run on the controller or through an executor

For a first deployment, configure one provider, test it, then add routing rules only when you need different models for different jobs.

Image tools offer configured models from active providers visible to the caller,
using `provider_id/model_id` references to avoid ambiguity. Omit `model` to use
the image-generation route; its resolved provider/model is shown as the default.
Options are rebuilt when a new turn's runtime is created, including in an existing
conversation. An already-running turn retains its current tool schema.

For Gemini image generation and editing, `size` is a sizing hint rather than
exact output dimensions: `WxH` maps to the nearest supported aspect ratio and
1K/2K/4K resolution tier. Gemini 2.5 Flash receives only the aspect ratio because
it does not support selectable resolution. Missing, `auto`, or invalid sizes
leave provider defaults unchanged. This applies to controller and executor
inference; OpenAI image sizes are passed through unchanged.

### Model discovery metadata

**Discover** lists available wire model IDs and enriches them with hosting-provider
catalog metadata. The same resolver supplies runtime metadata and manual model
enrichment. It loads reported context/input/output limits, capabilities, supported
parameters and reasoning values, token and cache prices, model mode, and other
pricing units (for example transcription prices per second). Provider-reported
fields take precedence over catalog fields; saved model overrides take precedence
over both. Discovery never changes saved overrides.

For OpenAI-compatible endpoints, the protocol is not the hosting identity. Cognis
recognizes exact known API hosts, including Groq, and preserves publisher
namespaces such as `openai/gpt-oss-20b`. For an unrecognized compatible endpoint,
set the provider advanced setting **catalog_provider** to its LiteLLM provider
name only when that catalog describes the actual host (for example `groq` behind
a private gateway). This setting changes metadata lookup, not inference routing.
Unknown compatible endpoints do not inherit OpenAI pricing merely because their
model IDs resemble OpenAI model names.

Metadata can be partial. Missing/null fields remain unknown in discovery, and
catalog lookup status and field sources are returned in `provider_metadata`.
Runtime still uses existing safety defaults when limits are unknown; the editor
does not present or save those defaults as discovered facts. Catalog prices are
estimates, not account-specific billing quotes. Live provider endpoints need not
report prices or every capability. Existing richer proxy and Ollama adapters
continue to supply their own metadata. Saved discovery snapshots can enrich
runtime metadata for 60 seconds; saving selected fields preserves them as model
configuration, and changing provider configuration prevents snapshot reuse.

### Provider health and usage

Enabled providers appear in the dashboard's compact Providers strip. Notifications
is the default tab when issues exist. Use the chevron beside the tabs to collapse
or expand the panel; the tabs and counts remain visible even with a single tab.
Selecting a different tab opens its content; clicking the current tab toggles
the panel. This browser remembers the collapse choice across visits.
The activity sidebar and provider editor use the same cached observations.

Provider settings include **Automatic health and usage checks**, a check interval
(default **15 minutes**), and remaining-quota thresholds (warning **20%**, critical
**0%**). Critical must not exceed warning. Checks use subscription usage endpoints
or a read-only metadata endpoint; they never generate an LLM response. Connectivity
does not guarantee that generation will succeed. Unsupported checks show unknown.
Executor-hosted connectivity probes are currently unsupported.

Disabling automatic checks stops all automatic upstream refreshes, including when
opening a view. Cached usage stays visible and the refresh icon still works.
**Refresh now** explicitly refreshes the shared cache; ordinary loading reuses it
until its deadline. A successful earlier check postpones the scheduled refresh.
Database leases coordinate manual and scheduled checks across controller replicas.

Last-refreshed timestamps older than one hour are amber and marked stale. Failed
checks preserve the last successful observations and back off. Quota issues are
evaluated from fresh, unexpired windows and appear only inside Cognis, not through
push or external notification channels. Anthropic API-key limits come from previously
observed response headers, not a proactive usage API; refreshing cannot make those
observations fresh. Without observations, usage is unknown.

Controller-hosted ElevenLabs API keys report subscription credits, remaining
credits, plan, and the provider's actual reset date through the same monitor.
These are credit units, not necessarily input characters; model credit rates
can differ. Enabled usage-based billing and its reported cap are kept separate
from the included allowance. Missing counts or restricted subscription access
mean unknown quota, not exhausted credits or an inference outage. A quota
permission refusal clears the old meter instead of presenting it as current.
Executor-hosted ElevenLabs credentials do not currently support this quota read.

## Federation

These settings decide which other Cognis instances may take part in federation.
Only an administrator can change them, in **Settings → Federation**
(`/settings/federation`), with `manage_federation`, `manage_settings` or the
settings API. They apply to the next request. See
[Federation](deployment.md#federation) for what else must be true.

The Federation section says whether federation is active and, if it is not, what
to do about it. **Who may connect** sets `federation.mode`: *Everyone* (`open`),
*Trusted only* (`allowlist`) or *Nobody* (`off`). Below it you add and remove
trusted and blocked instances by their address; you can leave out `https://`.
Turning federation off or switching to trusted only asks first: the shares that
this stops are paused, and they come back when you allow the instance again. Rate
limits, key IDs, delivery backlogs and retries are not shown; an agent manages
them with tools.

While federation is active, people see three more options in their profile:
**People on other Cognis servers can find me**, **List me on servers that this one
trusts** and **Short handle**. See
**People on other Cognis instances** on this page.

Instances that trust each other also share a directory. Each one shows the other the
name, username and bio of the people who chose to be listed, and nobody else. Both
administrators have to add the other instance to their trusted ones. Your Cognis reads
the directory every hour and searches in its own copy, so a name that people type is not
sent anywhere. Only a complete handle such as `@bob@cognis.example.org` asks the server
in it.

A trusted instance can also say who signs in here. People who have an account on both
can link them and then sign in here with their home Cognis instead of their password.
Whoever runs a trusted instance can therefore sign in to the accounts here that are
linked to it, unless the account has MFA here. The sign-in page offers this as soon as
at least one instance is trusted, and does not say which. See
[Signing in with your home Cognis](security-and-privacy.md#signing-in-with-your-home-cognis).

Instances that trust each other also show each other the apps that people offer to trusted instances. Your Store then
has a section [From other Cognis instances](packages.md#apps-from-other-cognis-instances).
There is no further setting. When you stop trusting an instance, its apps leave the Store
at once; apps that people already have keep working.

| Setting | Default | Meaning |
|---|---|---|
| `federation.mode` | `open` | `open`: every instance that is not blocked. `allowlist`: only trusted instances. `off`: none |
| `federation.trusted_instances` | `[]` | Origins such as `https://cognis.example.org`. What their people share needs no acceptance, they can read the directory of people who chose to be listed, and they can sign in their people to accounts here that are linked to them. Instances that trust each other also exchange the apps that people offer |
| `federation.blocked_instances` | `[]` | Origins that never take part, in any mode, also when they are trusted |
| `federation.inbound_requests_per_minute` | `600` | Requests that one other instance may send |
| `federation.principal_requests_per_minute` | `120` | Requests that one person on another instance, or one access key, may send |
| `federation.a2a_max_concurrent_tasks_per_agent` | `2` | Messages from other instances and from programs with an access key that one agent works on at the same time. More are rejected |
| `federation.a2a_tasks_per_principal_per_hour` | `30` | Messages that one person on another instance, or one access key, may send to agents here in an hour |
| `a2a.access_keys_enabled` | `true` | Whether programs outside Cognis can use agents with an access key. Independent of the federation mode and the trusted instances. Off refuses every request with a key and issuing new ones |

Every controller replica counts requests on its own, so the effective limit is the
setting times the number of replicas. The two limits for agents count in the database,
for all replicas together. In addition, one client address may send at
most twice `federation.inbound_requests_per_minute`. This limit counts every
request, before the sender is proven.

A blocked instance gets the same answer as an instance that cannot prove who it is.

The mode and both lists also hold for
[agents and programs outside Cognis](deployment.md#agents-and-programs-outside-cognis), by
their address.

In `allowlist` mode every allowed instance is trusted, so what arrives from there
needs no acceptance. Trusting an instance later does not accept what already waits.
After you remove the block, waiting events are sent. Use `retry_delivery` to send
them at once.

## Notification inbox

The bell opens `/notifications`: a persistent, personal inbox with an unread
count, history, an **Unread** filter, and **Mark displayed as read**.
New shares, access changes, and revoked access to agents, projects, and knowledge
bases appear here. Repeating an unchanged grant does not create another entry.
Knowledge-base grants currently have one read-only role, so note-only edits are
not access changes.

Unread inbox items also appear in the dashboard's **Notifications** tab alongside
live system and provider notices. Reading an inbox item does not resolve an
approval, dismiss a system issue, or change access. Approval prompts keep their
existing attention actions. Notification links check current access; history
does not restore a revoked grant.

New entries produce an in-app toast while the app is focused and use the existing
browser/PWA Web Push subscription when enabled for the recipient's device. Push
and realtime hints are best effort. The inbox survives restarts and refreshes on
reconnect, focus, and periodically while visible. Existing history is not replayed
as push after a restart. There is no email delivery in this feature.

### System notices

Problems Cognis finds on its own, such as a failed Doctor check, a missing
capability or a new model, appear once per problem with a severity mark. **Ask ‹your
assistant› to fix it** sends the notice to your main assistant's chat; **Discuss**
opens that chat. A notice shows **Resolved** when the problem is gone.

## Chat loops

Two settings bound how long a `/loop` keeps firing (see
[Using Chat](using-chat.md#repeating-a-prompt-with-loop)):

| Setting | Default | Effect |
|---|---|---|
| `loop.default_expiry_days` | 7 | Lifetime of a loop started without `--for`. Capped to the maximum. |
| `loop.max_expiry_days` | 30 | Longest lifetime `--for` may request. |

Both apply to loops created after the change; existing loops keep their expiry.

## Secrets

Secrets are stored encrypted and can be reused by tools, MCP servers, channels, and provider configurations.

Use the secrets section when you want credentials managed inside Cognis rather than only through environment variables.

**System secrets belong to the instance.** A secret with the scope `system`, which
only administrators manage, is used only by configuration the instance owns: shared
providers, shared MCP servers, shared channels and agents owned by the instance.
Your own configuration (a personal MCP server, a channel account, the allowed
secrets of your agent, a personal provider) reads only your own secrets, also when
you are an administrator; the one exception is an active administrator's personal
LLM provider. When such a configuration names a secret that exists only as a system
secret, it stops before anything is sent and says which secret to store as your own.

An administrator can list the configurations that rely on a system secret this way
with a read-only query on PostgreSQL. It prints IDs, owners and secret names, never a
value:

```sql
WITH system_names AS (
  SELECT name FROM secrets
  WHERE user_email = 'system@cognis.local' AND scope = 'system' AND agent_id IS NULL
    AND length(encrypted_value) > 0
), uses AS (
  SELECT 'channel' AS kind, c.account_id AS id, c.user_email AS owner, r.value AS name
  FROM channel_accounts c,
       json_each_text(CASE WHEN json_typeof(c.credential_refs) = 'object'
                      THEN c.credential_refs ELSE '{}'::json END) r
  UNION ALL
  SELECT 'agent', a.agent_id, a.owner_email, s.value
  FROM agents a,
       json_array_elements_text(CASE WHEN json_typeof(a.permissions -> 'allowed_secrets') = 'array'
                                THEN a.permissions -> 'allowed_secrets' ELSE '[]'::json END) s
  UNION ALL
  SELECT 'agent override', o.agent_id, o.owner_email, s.value
  FROM system_agent_overrides o,
       json_array_elements_text(CASE WHEN json_typeof(o.permissions_override -> 'allowed_secrets') = 'array'
                                THEN o.permissions_override -> 'allowed_secrets' ELSE '[]'::json END) s
  UNION ALL
  SELECT 'mcp server', m.server_id, m.owner_email, substr(v.value, 9)
  FROM mcp_servers m,
       json_each_text(CASE WHEN json_typeof(m.env) = 'object' THEN m.env ELSE '{}'::json END) v
  WHERE v.value LIKE '$secret:%'
  UNION ALL
  SELECT 'mcp server', m.server_id, m.owner_email, substr(v.value, 9)
  FROM mcp_servers m,
       json_each_text(CASE WHEN json_typeof(m.headers) = 'object' THEN m.headers ELSE '{}'::json END) v
  WHERE v.value LIKE '$secret:%'
  UNION ALL
  SELECT 'mcp server', server_id, owner_email, substr(auth_config ->> 'client_secret_ref', 9)
  FROM mcp_servers WHERE auth_config ->> 'client_secret_ref' LIKE '$secret:%'
  UNION ALL
  SELECT 'llm provider', p.provider_id, p.owner_email, p.config -> 'auth_config' ->> 'secret_name'
  FROM llm_providers p
  WHERE p.config -> 'auth_config' ->> 'mode' = 'secret'
    AND NOT EXISTS (SELECT 1 FROM users u WHERE u.email = p.owner_email
                    AND u.role = 'admin' AND u.is_active)
)
SELECT DISTINCT kind, id, owner, name FROM uses
WHERE owner IS NOT NULL AND owner <> 'system@cognis.local'
  AND name IN (SELECT name FROM system_names)
  AND NOT EXISTS (
    SELECT 1 FROM secrets s
    WHERE s.user_email = uses.owner AND s.name = uses.name
      AND s.scope IN ('agent', 'user', 'global') AND length(s.encrypted_value) > 0)
ORDER BY kind, owner, id;
```

Each row is a setup that stops working: its owner stores their own secret under that
name, or an administrator moves the configuration to a shared one. An MCP server runs
with the values of the executor owner, and an agent with those of whoever runs it, so
the query checks the configuration owner and can list a setup that still works.

The same area now also exposes structured **credentials** for agent-facing
authentication flows. Use credentials when you need metadata and typed payloads,
for example:

- username/password login records
- tokens scoped to a target URL or domain
- saved browser authentication state
- MFA-related recovery material such as TOTP seeds or recovery codes

### Vault connections

Above the credentials list (`/settings/secrets`), the **Vault connections** card
connects your own Bitwarden or Vaultwarden vault. Agents can then link items from
it as credentials; the values stay in the vault. Each user manages their own
connections, and an administrator cannot see or use another user's.

**Connect a vault.** Choose **Connect a vault**, name the connection and pick a
server: Bitwarden US cloud, Bitwarden EU cloud, or Vaultwarden / self-hosted
(an `https://` address such as `https://vault.example.org`). The Bitwarden cloud
options are marked *Unverified*: Cognis has not been tested against a live cloud
account. Then pick an existing vault account or enter a new one: the account
email, the API client ID and client secret, and the master password. Cognis
stores them as a credential that only you can manage; agents cannot request,
read or be granted it, and it is never shown again. **Test** signs in with a
temporary client and reports the number of items and collections, or why it
failed. Tests are limited to five a minute. Testing with newly entered account
details first saves them as a credential, because the test signs in with a saved
account. Cancelling the form or a failed test does not delete that credential;
delete it from the Credentials list if you do not want it.

**Manage a connection.** Select it to see its state (Connected, Connecting,
Offline using the last sync, Off, or the reason for a failure), the server,
the account, its access, the number of linked credentials and its operators. From
there you can **Test connection**, switch **Enabled** off and on, **Edit** it (name,
server, account, access, operators) or **Delete** it. A change applies at the next use
without a restart. A vault account that a connection uses cannot be revoked or
deleted until you change or delete the connection.

**Delete warning.** Deleting a connection deletes every credential linked to it
and removes the agents' access to them. The items stay in your vault.

**Read-only or not.** A connection is **Read-only** until you turn that off, and one made
before this setting existed stays so. Without it:

- When an agent asks you for a value, it can ask you to keep it in the vault. The request
  shows the vault, the collection and the website; you type the value, and Cognis creates
  the item and links it. A new value for a linked credential goes into its vault item.
- An agent can move the item behind a linked credential to the vault's trash, after it has
  read what uses it. Cognis never deletes an item for good; restore it in the vault and
  the credential works again.

What may be changed is up to the vault: give the account Cognis signs in with only the
organizations, collections and rights it should have. **New items go to** chooses the
collection of new items among those the account may add to. *The account's own items* are
visible only to that account, so choose a collection when the account is a separate one.

**Operators.** Under **Agents that can link items**, tick your own agents to make
them operators of the connection. An operator links vault items with
`request_credential` without asking you first; every other agent asks, and you
only approve or deny. Being an operator gives no right to change the vault. Removing
an operator keeps the links it made.

**Linked credentials.** In the credentials list a credential linked to a vault
shows a *Vaultwarden* badge, the name of its vault connection and **Used by**,
the agents that may use it, and can only be deleted: deleting removes the link,
never the vault item. A vault account that a connection signs in with cannot be
deleted until that connection is deleted or switched to another account.

## Web search

The web search section controls which search provider integrations are available to the workspace. Configure this early if your agents or tools need live web results.

## Executors

The executors section lets you inspect:

- configured executor instances
- connection and readiness state
- enabled tool groups and tools
- assigned MCP servers
- token generation for remote executors

This is also where you decide whether local executor modes should remain enabled in production.

Executor cards also include **Browser Automation** settings for Playwright-based
browser tools. These control whether browser automation is enabled on the
executor, whether browser binaries may be auto-installed, whether headed mode is
allowed, whether persistent local profiles are enabled, and how many concurrent
browser sessions the executor should allow.

For a human-like local browser setup, the main browser settings to look at are:

- `Persistent local profiles`: keeps Playwright user data on that executor so cookies and local storage persist across runs
- `Default profile mode`: choose whether normal `browser_open` calls default to `persistent_local` or `ephemeral`
- `Realistic launch defaults`: uses a stable desktop-like viewport and reduced automation signals
- `Auto-start Xvfb`: on Linux, starts a virtual X server for headed browser launches when no real `DISPLAY` is available

Use `persistent_local` defaults on sticky local executors that should behave
more like a human browser. Use `ephemeral` defaults on temporary executors or
when you want a clean context for every run.

## Tools and MCP servers

The tools section inside settings manages step profiles and shared MCP server definitions. MCP servers are configured globally and then assigned to executors.

Admins manage **step profiles** at the top of the tools section. A profile
decides which tools a workflow step, task, agent or chat can use; the default
profile applies everywhere else. An agent selects its profile in its Tools tab,
and a chat in the tool-profile chip of its details row (it applies from the next
message). In a chat the chat's profile wins over the agent's; in a task the
step's wins over the task's, then the agent's. A hard profile at any level also
limits every more specific one. Managed channel conversations stay limited to the
tools chosen when the channel was created. Each profile has a mode:

- **Soft**: the profile's tools are shown directly and every other tool stays
  available through tool search.
- **Hard**: steps can see and call only the tools the profile selects.

The editor selects tool groups by capability and adds single tools from a
picker that lists builtin, executor, MCP and skill tools; you can also type a
selector such as `source:local_mcp`. Built-in profiles can be edited, duplicated
and reset. Custom profiles can be deleted: a profile still used by tasks,
schedules, agents or chats needs a replacement profile, which takes over those
uses. A profile used by a workflow, by the workflow an unfinished task runs, by
a chat continued from a task step, or by a document's chat must be changed or
finished there first. You see how many uses there are; IDs are shown only for
your own resources. If a profile disappears anyway, whatever used it stops with
"Step profile ‹id› is no longer available" instead of running with other tools:
the task step fails or asks for attention, the chat turn is refused, and a
document chat shows the message in its panel.

This split matters because agents inherit tools from their executor rather than talking to MCP servers directly.

A value of an MCP server (an environment variable, a header, the OAuth client secret
or the bearer token of one agent) can be a **Stored value**. **Choose…** opens one
list of what Cognis keeps and of the items in your connected vaults; pick the value
and its field, or save a new one. Picking a vault item links it as a credential, with
no access for any agent. A server that misses a value shows which one and why, and a
changed value reaches a running server by itself. See
[Stored values in MCP servers](tools-and-skills.md#stored-values-in-mcp-servers).

HTTP MCP servers can use controller-managed OAuth when their authentication mode
is set to `oauth2`. Cognis starts an authorization challenge, stores the
resulting tokens encrypted per user/server/provider/resource, refreshes them on
the controller, and sends only a bearer access token to the executor. OAuth is
available only for HTTP MCP transports; stdio servers still use command,
arguments, environment, and secrets.

MCP OAuth supports authorization-code + PKCE for providers that accept the
Cognis callback URL, and OAuth device-code flow for providers that advertise a
`device_authorization_endpoint`. Leave the flow on `auto` unless a provider
requires a specific mode. Device-code challenges show a verification URL and
user code; after the operator authorizes in the provider browser page, Cognis
polls the provider, stores the resulting token, and resumes MCP configuration
without requiring a public redirect URI.

Some providers accept only a localhost (loopback) redirect URI. The callback
mode decides where the authorization-code redirect goes:

- `auto` (default): a configured redirect URI decides (loopback host means
  loopback); a selected OAuth executor uses its loopback listener; otherwise
  Cognis registers its public callback and falls back to a loopback redirect
  when dynamic client registration rejects the public one. Without
  `COGNIS_PUBLIC_BASE_URL`, `auto` uses the loopback redirect.
- `controller_public`: the provider redirects to the Cognis callback URL.
- `executor_loopback`: an executor opens a one-time listener on `127.0.0.1`.
  A browser running on that executor completes automatically.
- `loopback_manual`: the redirect points to `http://127.0.0.1:8976/oauth/callback`
  (or the configured loopback redirect URI) and nothing listens there.

For both loopback modes, approve access in any browser. When the final page
fails to load, copy its full address and paste it into the authorization panel
in **Settings → Tools** or in the chat authorization request. Cognis checks that
the address belongs to your pending authorization and exchanges the code on the
controller, so a headless executor does not need a browser.

Do not configure a static `Authorization` header on an OAuth MCP server. Non-auth
headers such as feature flags or tenant IDs may still be configured.

This is separate from the top-level `Tools` workspace:

- `Settings -> Tools` manages MCP server definitions and attachment points
- `Tools` lets you inspect the tool registry and manage skills

## System diagnostics

The system tab is the best place to confirm that a new deployment is healthy. It shows:

- readiness checklist
- provider health
- database details
- JWT key fingerprint
- configuration summary, with the last outcome of each single sign-on provider
- system settings editor for advanced operators

If the workspace says setup is incomplete, the system tab usually explains why.

## Users and account

Admins can manage users from settings, including:

- create user
- edit name or role
- disable or re-enable access
- delete users

Individual users can also manage their own API keys and account details from the account area.

### Single sign-on

With [single sign-on](deployment.md#single-sign-on) configured:

- **Add user** accepts no password. That person signs in only through a provider
  that confirms their address; their account area has no password or MFA section.
- The user list shows the providers each person signs in with, and **No password**
  for accounts without one. **Unlink** in the user editor removes a provider and
  signs the person out everywhere; an account without a password links again at its
  next sign-in, so disable the account to end access.
- Each person links and unlinks providers in **Settings → Account → Single
  sign-on**. Linking needs the password and authentication code; in the macOS app,
  link in a browser.
- `security.sso_auto_provision_domains` (System settings) lists email domains whose
  people get an account at their first sign-in. Empty, the default, creates none.

### Your profile

Each person edits their own profile in **Settings → Account**: avatar, display
name, username and an optional bio of up to 280 characters.

A username is unique on the Cognis instance. It has 1 to 32 lowercase letters,
digits, `.`, `_` or `-`, and starts and ends with a letter or digit. Some names,
such as `admin`, are reserved. Cognis creates the first username from the email
address, so `alice@example.com` becomes `alice`, or `alice-2` when that is taken.
The upgrade gives every existing account a username in the same way.

Wherever you share with a person, you can type their username, with or without
`@`, instead of the email address. You still sign in with your email address.

Admins can change a person's username when they edit that person in Settings.
A username that people on other servers already know can no longer change. It also
stays taken when its account is deleted, even for a new account with the same email
address. Otherwise the next person with that name would get what others shared with
the first one.

### People on other Cognis instances

While [federation](deployment.md#federation) is active, a person on another
instance has a handle such as `@bob@cognis.example.org`. The part after the second
`@` is their instance. `bob@cognis.example.org` without the first `@` is an email
address as long as somebody here has it.

Other instances can look you up only by your exact handle. They then see your name,
bio and avatar, and never your email address. Accounts that existed before the
upgrade cannot be looked up until the person allows it. Your username becomes fixed
when somebody elsewhere first sees it: when another instance reads your profile or the
directory with you in it, when you share something, or when you open, accept or decline
something from there. It also becomes fixed when you set a short handle.

**List me on servers that this one trusts** is off until you turn it on. People on
instances that your administrator trusts, and that trust yours, then find you by a part
of your name or username, and see your name and bio. This works also when others cannot
look you up by your exact handle. When you turn it off, you disappear from their search
with the next hourly read, or after a day if their instance cannot reach yours.

#### A short handle on your own domain

Your handle names the server of your Cognis, for example `@alice@cognis.example.org`.
If you have a domain of your own, people can also find you by a shorter name on it, such
as `@alice@example.org`.

1. Enter it as **Short handle** in **Settings → Account** and save.
2. Let the domain point to you. The settings show what it must serve: a small answer at
   `/.well-known/webfinger`. A domain can also forward requests for that path to your
   Cognis, if the name in the short handle is your username. See
   [Short handles on another domain](deployment.md#short-handles-on-another-domain).
3. **Check again** tells you whether it works.

A short handle works only while the domain points to you and people on other instances
can find you. Others see it next to your instance, never instead of it. When the domain
stops pointing to you, it disappears within a day. Whoever controls the domain decides
whom the name leads to.

What people on other instances share with you waits until you accept it, unless an
administrator trusts their instance. The sender does not learn that it waits. You can
decline it, also later, and block the person or their whole instance for yourself. A
block declines everything that you have from there. Removing it brings nothing back.
See [Shared from other instances](content-and-sharing.md#shared-from-other-instances).
While you block somebody, they cannot use the agents that you shared with them either.

**Settings → Account → Blocked on other instances** lists whom you blocked and
removes a block. Declined shares do not come back.

See [Share with people on other Cognis instances](content-and-sharing.md#share-with-people-on-other-cognis-instances)
for what you can share and how a shared document opens. You can also
[let them use an agent of yours](creating-agents.md#people-on-other-cognis-instances).

Your own agents can do the same for you, in your chats and tasks:

| Tool | What it does |
|---|---|
| `my_profile` | Reads and changes your name, username, bio, avatar, short handle, whether others can look you up and whether trusted instances list you. Checks whether your short handle works and says what its domain must serve |
| `incoming_shares` | Lists, finds by title, reads, accepts, stars and declines what arrived from other instances |
| `federation_blocks` | Lists, adds and removes your blocks |
| `document_people` | Shares your documents with people here and on other instances, and ends it |
| `external_agents` | Adds, lists, renames, refreshes and removes [agents outside Cognis](creating-agents.md#agents-outside-cognis) |

For projects, see [Native agent management](projects.md#native-agent-management).

The tools always act for you. Agents that somebody shared with you, delegated agents,
managed channels and document chats do not get them. `incoming_shares` and
`federation_blocks` are there only when your Cognis has a federation key.

## Recommended operator flow

For a fresh environment, this order usually works best:

1. confirm diagnostics and readiness
2. configure provider and routing
3. add secrets if needed
4. configure executors and MCP servers
5. create agents
6. optionally add channels and pairing policies
7. optionally add schedules for recurring work
