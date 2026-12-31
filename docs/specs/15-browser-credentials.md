# Browser Automation and Credentials

## Goal

Add browser automation to Cognis in a way that preserves the controller/executor
separation, keeps plaintext credentials out of LLM context, and works on both
sticky local executors and temporary cloud executors such as Kubernetes pods.

This spec introduces:

- Playwright-based browser automation on executors
- first-class credential records for agent-facing authentication
- controller-mediated auth request flows that bypass the LLM for secret values
- controller-mediated MFA challenge flows for OTP, push approval, and manual continuation
- portable browser auth state persistence using Playwright `storageState`

## Non-Goals

Not part of the initial implementation:

- desktop or OS-level computer use outside the browser
- full persistent browser profile directories as the primary session model
- controller-side browser execution
- tools that return plaintext secret or credential values to the LLM
- exact in-memory browser/page resume after executor loss

## Design Principles

1. Controller owns durable truth.
2. Executor owns ephemeral browser runtime.
3. Browser sessions are rehydratable, not resumable.
4. Plaintext credentials never enter LLM context.
5. Browser automation remains executor-native only.
6. Production deployments must support temporary executors.

## Terminology

### Secret

A low-level encrypted sensitive value or encrypted payload managed by Cognis.
Secrets are the storage/security primitive.

Examples:

- API key
- password
- bearer token
- encrypted JSON payload

### Credential

A higher-level authentication record intended for agents, tools, and user-facing
auth flows. Credentials are structured, typed, and carry metadata describing
what they are for.

Examples:

- username/password for `github.com`
- token for a specific API endpoint
- TOTP seed for an authenticator-backed login flow
- saved Playwright browser auth state for `https://github.com`

Conceptually:

- `secret` = secure storage primitive
- `credential` = structured auth domain object built on top of secure storage

## Architecture Summary

### Controller Responsibilities

The controller owns all durable state related to authentication and browser
automation policy:

- credential records and metadata
- encrypted credential payloads
- vault connections, their operators and the per-replica vault clients that
  resolve linked credentials
- agent permission checks for credential access
- auth request and re-auth notifications
- browser auth state persistence metadata
- artifact metadata for screenshots/downloads
- executor capability-aware scheduling
- audit events and policy enforcement

The controller must never execute browser actions directly.

### Executor Responsibilities

The executor owns ephemeral runtime state only:

- Playwright browser processes
- browser runtime leases
- browser contexts and pages
- local resolution of controller-approved credential refs
- temporary download/upload materialization
- runtime cleanup on cancellation, timeout, or disconnect

Executors must not persist decrypted credentials or browser auth state to disk
except temporary runtime files that are cleaned up when the runtime lease ends.

## Cloud-Native Model

This design is cloud-native when implemented with these rules:

1. Live browser state is executor-local and ephemeral.
2. Durable auth state is controller-owned and encrypted.
3. Temporary executors restore auth from controller-owned records.
4. Executor loss fails the active browser lease instead of pretending the page
   can resume exactly where it left off.
5. Workflows retry from a defined step boundary and may rehydrate auth state on
   another executor.

This model supports:

- executor groups
- short-lived Kubernetes pods
- remote WebSocket executors
- task-scoped browser work on a hardened browser executor pool

This model does not guarantee:

- exact DOM or navigation resume after executor loss
- portability of all authenticated sessions across IP/device changes
- headed/manual browser flows on generic cloud executors

## Credential Records

Credential records are first-class Cognis metadata objects.

Suggested fields:

- `credential_id: str`
- `user_email: str`
- `scope: str`
- `agent_id: str | None`
- `kind: str`
- `label: str`
- `description: str | None`
- `metadata: dict[str, Any]`
- `encrypted_payload: bytes`
- `source: str` (`builtin` by default; `vaultwarden` for a linked row)
- `external_ref: dict | None` (the locator of a linked row, never shown to the model)
- `version: int`
- `status: str`
- `created_at: datetime`
- `updated_at: datetime`
- `last_verified_at: datetime | None`
- `expires_at: datetime | None`
- `revoked_at: datetime | None`

Initial credential kinds:

- `text`
- `token`
- `username_password`
- `totp_seed`
- `recovery_codes`
- `browser_storage_state`

Further kinds added later: `claude_code_profile`, and `bitwarden_account`, the
login of a user's vault. `bitwarden_account` is a user-only kind: only the owner
creates it and no agent can request, be granted, list or resolve it (see
[Security Model](#security-model)).

Suggested status values:

- `active`
- `expired`
- `revoked`
- `invalid`

## Linked Credentials

A credential row has a `source`. `builtin` rows hold an encrypted payload.
Other sources (today only `vaultwarden`) hold a locator, `external_ref =
{connection_id, item_id}`, and an empty payload; the value is read from the
source whenever `$credential:<id>.<field>` is resolved. Linked rows:

- never copy a value into Cognis; they keep only the connection and item IDs,
  the label (by default the item name) and `domain`/`origin` metadata taken from
  the first website of the item. That metadata names the site in listings; where the
  value may be entered follows every website of the item
  ([Where a credential may be entered](#where-a-credential-may-be-entered));
- are resolved through the same grant, scope, status and expiry checks as
  built-in rows (a grant is always required, and `ephemeral` never applies);
- refuse `upsert_credential`, auth-challenge answers and browser auth-state
  saves with `credential_externally_managed`; delete and revoke change only the
  local link;
- must name a field (`$credential:mail.password`); `kind` derives from the item
  type: login → `username_password` (fields `username`, `password`, `otp`, `notes`
  and custom `fields.<name>`), SSH key → `text` (`private_key`, `public_key`,
  `notes`), secure note → `text` (`notes` and custom fields). `otp` returns the
  current TOTP code, never the seed. A field the account may not view (a password
  in a collection shared as "view, except passwords") fails with
  `credential_field_not_allowed`; other item types (cards, identities) are not
  linkable;
- are resolved by the controller (`resolve_ref`, the same path as MCP bindings and
  skill-tool credentials) at tool use time; the value is injected only into that
  call and executors never contact the vault;
- can also be named by a configuration, today that of an MCP server. The
  configuration's owner is then the authority instead of an agent's grant
  (`resolve_owner_value`); see [Tool system](06-tool-system.md#stored-values-of-mcp-servers);
- belong to one connection owner: only the user who owns the connection can
  list, link or resolve items of that connection. Linking as another user fails
  with `credential_source_not_allowed`; a row of another user resolves as
  `credential_source_unavailable`.

`CredentialResponse.source` (API) and the credential list in the UI show the
source; the UI marks linked rows with a Vaultwarden badge. Their value changes through a
request ([Writing to a vault](#writing-to-a-vault)) or in the vault itself.

### Vault connections

A connection is a user-owned record in `credential_store_connections`
(migration 231); every operation is scoped to the owning `user_email`, and
another user's connection is `not_found` (the `admin` role grants nothing extra).

| Column | Meaning |
|---|---|
| `connection_id` | `csc_` plus 16 hex characters |
| `name` | 1–80 printable characters, unique per user (`name_conflict`) |
| `provider` | `bitwarden` (the only one) |
| `server` | `bitwarden_us`, `bitwarden_eu` or `custom` |
| `base_url` | set exactly when `server = custom`; `https` only, no credentials, query or fragment |
| `credential_id` | the user's active `bitwarden_account` credential (composite FK, `ON DELETE RESTRICT`) |
| `enabled`, `revision` | `revision` grows on every real change (name, server, URL, account, `read_only`, collection or `enabled`) |
| `read_only` | true unless the owner opened the connection for changes (migration 235; older connections stay read-only) |
| `new_items_collection_id` | the collection of new items; `NULL` keeps them among the account's own items. Cleared when the server or the account changes |
| `writes` | counts writes of Cognis, see [Writing to a vault](#writing-to-a-vault) |
| `last_ok_at`, `last_error_code`, `last_error_at` | persisted health, see below |

The account credential has kind `bitwarden_account` and exactly four non-empty
text fields: `email`, `client_id`, `client_secret`, `master_password`
(`credential_invalid_payload` otherwise); it is always `scope=user`. A credential
that a connection uses cannot be revoked or deleted
(`credential_in_use_by_store`). Migration 230 adds `credentials.source` and
`external_ref`, migration 232 the operators table; each has an idempotent
bootstrap path.

Servers: `bitwarden_us` and `bitwarden_eu` use `identity.`, `api.` and `events.`
under `bitwarden.com` / `bitwarden.eu`; they are marked `verified: false` because
they have never been tested against a live cloud account. `custom` takes any
`https` base URL and serves the same services under `/identity`, `/api` and
`/events`; it is verified against Vaultwarden 1.38.0 by contract tests
(`tests/contract/test_vaultwarden_contract.py` and `test_vaultwarden_writes_contract.py`).

REST (`/api/v1/credential-stores`, see [API spec](10-api-spec.md#credential-stores)):
list, get, create, patch, `enabled`, delete (`remove_links=true` is required when
credentials are linked, otherwise `credential_store_has_links`), `GET /servers`,
`POST /test` (a draft) and `POST /{id}/test`. A test uses a temporary client and
returns counts or a typed `error_code`, never a name or message; for a saved
connection it also persists the outcome. Tests are limited to 5 per minute per
user and replica (`429 rate_limited`). The service never reads or returns
credential values.

### Connection manager and fresh binding

`VaultwardenConnections` (`providers/credentials/vaultwarden_connection.py`) holds
one client per connection on each controller replica.

- **Lazy, background unlock.** The first use builds the client and starts the
  unlock in a background task; the caller waits at most 20 s
  (`Vaultwarden unlock timed out` is an `unreachable` failure). A failed unlock
  retries with backoff (5 s doubling to 300 s) while the client exists.
- **Fresh binding.** A client is bound to what it was built from: owner, revision,
  `enabled`, account `credential_id` and its `version`, server and base URL. Every
  use reads the connection row and the account version in one short database
  session, closed before any network access, and compares them. A difference
  retires the client; a missing, disabled or foreign connection raises
  `UnknownExternalConnectionError` (the same answer for each) without network
  access. There is no cross-use cache, so a change, disable or delete made on any
  replica takes effect at the next use there. After every await the manager
  checks that its client is still the current one. A sweep every 60 s revalidates
  unused clients so that a disabled connection does not keep its keys.
- **Idle close.** A client unused for 3600 s is closed: tasks cancelled, keys
  dropped (`forget`), HTTP client closed.
- **Snapshot.** The client keeps an encrypted `/api/sync` snapshot and decrypts
  single fields on demand; the master password and master key are discarded after
  unlock. The vault is re-verified at most every 30 s (parallel callers share one
  check). While it is unreachable the copy the replica already holds is served for
  at most 24 h after its last successful verification (a replica that never loaded
  the vault has none); then the connection reports `snapshot_expired`. Resolving
  serves a stale copy within that limit. Browsing and link planning refuse it:
  browsing returns `source_stale` while a copy within the limit exists but could
  not be re-verified, and `source_unavailable` otherwise (including after expiry);
  link planning answers `credential_source_stale` or
  `credential_source_unavailable` the same way, and a resolve after expiry fails
  with `credential_source_unavailable`. `snapshot_expired` is an internal
  health and status code, never a tool error. If the account's keys change, the
  client is dead and replaced.
- **Health.** `replica_state` (`idle`, `unlocking`, `ready`, `stale`, `error`) is
  what the answering replica holds and is not persisted. `last_ok_at`,
  `last_error_code` and `last_error_at` are written in short transactions of
  their own, fenced on `revision`, at most once per minute per connection and
  state; codes are `auth_failed`, `unreachable`, `tls_error`, `unsupported_kdf`,
  `protocol_error`, `rate_limited`, `account_missing`, `account_invalid`,
  `snapshot_expired`, never a server message. The owner sees them, with
  `replica_state`, only through `/api/v1/credential-stores`. The credentials
  provider `health()` is served without authentication by `/api/health` and
  `/api/health/providers` and spans every user, so it reports only the number of
  connections per state, for example `{"ready": 1, "error": 2}` under
  `providers.credentials.details.vaultwarden` (`/api/health`) or
  `credentials.details.vaultwarden` (`/api/health/providers`), with no connection
  ID or error code, and
  `degraded` while any connection is unlocking, stale or in error.
- **Device identity.** The device identifier is the UUID5 of
  `<connection_id>/<replica identity>` and the name `Cognis (<replica>)`. The
  replica identity is `COGNIS_CONTROLLER_ID` when set (`controller_id_explicit`),
  otherwise the hostname; a random per-boot ID would register a new device at
  every restart.
- **Access events.** Each value handed to a tool, an MCP server or an OAuth
  provider queues a "Cipher Client Viewed"
  event (type 1107) for the vault's event log. The queue is bounded (1000), sent
  in batches of 100 about 2 s after the first event, never retried and never
  blocks a resolve; failures drop the batch and are counted in
  `cognis_vaultwarden_view_events_total`.
- **Locks.** The per-connection build locks live as long as the process; the table
  only holds connection IDs that existed and were authorized.

Database coordination uses row locks: a transaction that checks a relation first
writes the row it checks (`credential_store_locks`). Lock order is connection,
then credential, then agents sorted by ID; a link approval takes its notification
claim first.

### Browsing a vault (`list_credentials`)

`list_credentials(store=..., collection=..., query=..., domain=...)` (the read-only
tool). Without `store`, or with `store="cognis"`, it lists the credentials granted
to the agent in its scope, built-in and linked alike (each entry carries `source`;
`query` filters labels; `collection` is a schema error). `domain` is a host or URL and
works for both kinds of store (`core/credential_search.py`): it finds the site and its
subdomains on a dot boundary, in `domain`, `origin` and `login_url`; a stored `domain`
is also found from its subdomains, because it covers them. This is a search only. Where
a credential may be used is decided by its binding alone. A vault `store` follows
the turn's credential owner (`turn_credential_owner_email`, see
[spec 28](28-agent-sharing.md)): only the owner's own turns browse, so a shared
agent on its owner's executor gets `owner_must_provide` and a turn without a
resolved owner `credential_owner_unavailable`, before anything is read, exactly as
`request_credential` refuses there. Otherwise `credentials.resolve_store` maps
`store` for the session user:

- a connection ID, then a connection name (exact match), among the user's
  **enabled** connections;
- the reserved alias `vault`, resolved before names, works only when the user has
  exactly one connection and it is enabled. With several connections (disabled
  ones count) and at least one enabled it is `store_ambiguous`, listing the
  enabled names and IDs; a lone disabled connection, or several all disabled, is
  `store_not_found`;
- an unknown, foreign or disabled store is `store_not_found`, the same answer for
  each.

The result has `store` (`connection_id`, `name`, `read_only`: whether the owner keeps Cognis from
changing the vault), `collections` (`id`, `name`) and
`items`. Each item has `connection_id`, `item_id`, `name`, `type` (`login`,
`secure_note`, `ssh_key`), `field_names`, `uri_origins`, `collections` (`id`,
`name`), `operator_mode` when the calling agent operates the connection, and
`linked_credential_id` when an active, user-scoped link of the item exists (the ID
an idempotent `link` request can reuse; it does not imply a grant). An item whose
link is revoked or has another scope carries `linked_credential_state:
"unavailable"` and no ID. `query` is a case-insensitive name substring and
`collection` an ID or name. At most 200 items are listed (`truncated`, `total`,
`hint`). It never returns values, collection keys or permission internals. A
locked, unreachable or stale source returns an error result with `error` set to
`source_unavailable` or `source_stale`. Any agent running in the user's session may
read this metadata, operator or not. Collection names are EncStrings under the
organization key; a collection whose name cannot be decrypted is left out of
`collections` (its items keep the ID, with a null name).

A hard step profile that admits `list_credentials` blocks only live browsing of a
vault: any `store` other than `cognis` is rejected, as is a `request_credential` that names a
vault or the ID of a linked credential (`store_not_in_profile` in the
agent loop, `tool_not_in_profile` from the tool router) and the vault is not read.
It does not hide granted linked credentials from the default listing, which shows
them like any granted credential. A hard profile without the tool rejects it with
`tool_not_in_profile`.

### Operators

Operators (`credential_store_operators`, migration 232) are agents that link
items of a connection without a per-item approval. They are managed only by the
owner over REST (`GET/PUT/DELETE
/api/v1/credential-stores/{id}/operators[/{agent_id}]`, or `operators` on create):
no agent tool reaches the service. An operator must be one of the owner's own,
non-system agents (`credential_store_operator_not_allowed` for a foreign, shared,
system or missing agent, with one answer for each). The mode is `read`;
`read_write` exists in the model and constraint but is refused
(`credential_store_mode_not_supported`).

A row counts only while its agent is still owned by the connection owner.
Deleting a connection or an agent removes its operator rows; removing an operator
keeps the links it made and their grants. A `request_credential` with `link` from
an operator creates no notification and does not pause the turn: one transaction
(lock order connection, credential, agent) re-checks the operator row, writes the
link and the grant, and records an `audit_log` entry (`credential_link_operator`:
agent, connection, credential ID, outcome; no values). The result has the
approved-link shape plus `"approval": "operator"`. If the operator row is gone by
then, the regular approval notification is created.

### Linking from an agent

`request_credential` accepts `link: {connection_id, item_id}`. Before a
notification exists the controller checks that the connection is registered
and owned by the session user, and that the item is in the current snapshot;
any failure is a tool error and no notification is created. With a link:

- `kind` is derived from the item type; an explicit conflicting `kind` is an
  error. `label` defaults to the item name; `required_fields` is empty;
  `scope` and `agent_id` are errors (the credential is `scope="user"` and the
  grant goes to the requesting agent, which the controller records in the
  payload as `origin_agent_id`; the approval owner grants to that agent and
  never reads `agent_id` of a link request). `credential_id` must be canonical
  (no leading or trailing whitespace, no control characters, no `.`, which
  separates ID and field in a `$credential:` reference), so insert, grant and
  reference use the same string;
- the `credential_request` notification carries `link: {connection_id,
  item_id, item_name, item_type, field_names}` for display and never a value,
  and the UI offers only Approve and Deny;
- approval goes through the same fenced resolution as any credential request
  (`resolve_credential_notification`): the notification is claimed, then, outside
  any transaction, the credential ID is checked as canonical, the item is read
  from the source snapshot (this also checks ownership and that the item exists)
  and the row and its metadata are built. One transaction then moves the
  claim to resolved and, only if that matched, inserts the link row and grants
  the requesting agent. A resolver that lost its claim, a deny, a replay and a
  failed grant leave no link row and no grant; an existing credential ID, a
  deleted item or a source failure is a rejected resolution that releases the
  claim. Linking is idempotent: an active row for the same user and ID that is
  linked to the same `connection_id` and `item_id` (same scope) is accepted, so
  a retried approval still reaches the grant. Any other existing row stays
  `credential_already_exists`. A typed value never overwrites a linked row
  (`credential_externally_managed`);
- the results of `list_credentials` with a vault `store` and of an approved link request contain
  vault-controlled text (item names) and go through the same untrusted result
  framing and output budget as routed tools. `list_credentials` of the default
  `cognis` store is framed the same way whenever it returns a linked credential,
  because an operator link's label and `origin`/`domain` metadata come from the
  vault item without approval; a result of built-in credentials only stays
  unframed.

An item that already has a usable link is not linked again under another ID: the call
returns `similar_credential_exists` with the existing one, unless `allow_similar` is
set (see [spec 06](06-tool-system.md#stored-credentials-and-secrets)).

Without `link`, the user types the value.

### Writing to a vault

Cognis writes to a vault only through a connection its owner opened (`read_only` false).
That is the whole policy of Cognis; which items and collections may change is decided by
the rights of the vault account. There are three writes: create an item, set fields of an
item, move an item to the trash. None deletes an item for good.

**From the call to the vault.** `core/credential_vault_request.py` plans a request before
anybody is asked: with `store` naming a vault it creates an item, with the ID of a linked
credential it sets fields of its item. Everything that is known then is refused as a tool
error. The notification has the kind `vault_item`, which no credential can have, so a
controller from before this feature refuses the answer, and `vault`: the action, vault,
item, collection, website, the mapping of form fields to item fields and, for a change,
the revision of the item. Never a value. It also has a digest of the server, the URL and the
account credential (row and version). A connection switched to another vault since then refuses
the answer (`vault_connection_changed`), because the person typed the value into a form that
named the first one. An item ID and revision would not tell: a restored copy of a vault has the
same ones. The confirmation of a trashing is bound to the same digest.

The transaction that records a write checks the digest again under the connection lock, so a
connection switched during the write gets no link to an item it cannot reach.

The answer goes through the same fenced resolution as any credential request. The vault is
written under the claim, before the transaction that resolves the notification, inserts
the link (or renews it: active, next `version`) and grants the requesting agent. A failure
after the vault write leaves the request open and the item without a link; sending the
form again completes it.

**Writes of the client** (`VaultwardenClient.create_item`, `update_item`, `trash_item`):

- They start from a snapshot verified at that moment, never from a stale copy.
- An update reads the item, compares its revision with the one the request saw, and sends
  the whole item back with `lastKnownRevisionDate`, so a concurrent change is refused by
  the client or by the server (`vault_item_changed`). Fields the client does not know are
  returned unchanged. The previous password goes to the item's history (at most five).
- The server has no idempotency key. The first eight bytes of every IV a request writes
  are an HMAC of its notification ID under the item's parent key. After a lost answer and
  on a repeated call the client finds its own write by them, and a repetition replaces
  only what the request wrote itself. An official client encrypts the whole item anew when
  it saves it, so nothing in it tells whose it was; an item of the same name that was
  added after the person was asked therefore refuses the creation (`vault_item_exists`).
- After a write without an answer the client looks at the vault for up to 20 s. If that
  settles nothing the outcome is `vault_write_uncertain`, which is safe to repeat.
- An item whose passwords the account may not see is not changed, because the whole item
  is sent.

**Other replicas.** Every write, also a failed one, increments `writes` on the owner's
connections to that server.
Each use reads the connection row, so a replica that has not verified its copy since then
asks the vault before it serves the next value. When the vault does not answer, a credential
of an item that got a new value is refused with `credential_source_stale` on a replica that
holds an older revision of that item (`last_verified_at` of every credential of the item has
the written revision); other credentials keep working from that copy.

Trash is an operation of `change_credential` and `manage_credentials`; see
[spec 06](06-tool-system.md#stored-credentials-and-secrets).

## Security Model

### Who sees what

| Party | Can see | Never sees |
|---|---|---|
| The user | their connections, status, error codes, link counts and operators; the account credential's metadata | the account secrets after they are saved (the API never returns payload values) |
| Any agent in the user's session | item metadata of the user's enabled connections through `list_credentials(store=...)`: names, types, field names, website origins, collection names, link state, its own `operator_mode` | values, collection keys, other users' connections, the account credential, whether a store exists for another user |
| An agent with a granted link | the same, plus `$credential:<id>.<field>` refs that the controller resolves into the tool call it authorizes | the value in model context (tool output must not echo it) |
| An operator agent | what any agent sees, and links items without approval | anything beyond `read`; it cannot change a connection or its operators |
| Another user, or an administrator | nothing: unknown, foreign and disabled stores answer the same | |
| The executor | a resolved value inside the one tool call it executes, like any credential | the vault; it never contacts it |

The controller is the only component that holds vault keys and talks to the
vault. The model only receives metadata and credential references.

### User-only vault account

`bitwarden_account` unlocks the owner's whole vault, so it is a user-only kind
(`USER_ONLY_CREDENTIAL_KINDS`). Every path refuses an agent:

- creation: `prepare_credential_write` requires `user_managed=True`, which only
  `POST /api/v1/credentials` sets; `request_credential` does not offer the kind;
- assignment: `update_credential_assignment`, `grant_credential_to_agent` and
  `grant_credential_to_agent_definition` raise `CredentialGrantError`, and
  `reject_user_only_credential_grants` rejects an `allowed_credentials` list that
  names one on every agent write that carries permissions;
- visibility: `list_credentials_for_agent` leaves it out;
- use: `resolve_ref` refuses it with `credential_not_allowed` whatever the grant,
  so no tool, skill program or MCP binding can read it. Only the connection
  manager reads it, through `read_owner_credential`, for the connection's owner.

### Operators are user-only

Operators are written only by the connection owner's REST calls (and `operators`
on create). No agent tool, including the `manage_*` tools, reaches
`CredentialStoreService`, so an agent cannot make itself or another agent an
operator. Only the owner's own non-system agents qualify, and the role is
re-checked inside the linking transaction.

### Trust boundary for vault text

Item names, field names, collection names and website origins are written by the
user or by whoever shares items with them. They reach the model only as
untrusted tool output: `list_credentials(store=...)` and an approved or operator
link result pass through `ToolRouter.present_controller_result`, the same
framing and output budget as routed tools, with at most 200 items per listing.
The default-store listing is framed the same way as soon as it holds a linked
credential, because an operator link's label (by default the item name) and its
`origin`/`domain` come from the vault without approval; a listing of built-in
credentials only keeps its previous, unframed form. The approval card shows the
item name as text.

### Changing a vault

A vault can change only while its owner keeps the connection open for changes, a setting
no agent tool reaches. An agent cannot write a value: the user types it into a form that
names the vault, item, collection and website. A new item gets one site at most, normalized to
its origin and read by the same rules as every credential
([Where a credential may be entered](#where-a-credential-may-be-entered)); an unreadable one, or one for a
note, which could not keep it, is refused before anybody is asked. A new value for an existing
item changes none of its websites: it may go to all of them and nowhere else. In both cases
`vault.browser_use` tells the person where, by the rules that will check the use, and the same
line ends the message, whatever description the agent wrote. An item without websites reads as
usable on any page, also when one of its credentials still remembers a site. The trash is the one change an agent makes without a form; it needs
a grant of the credential, the regular Intaris evaluation of a deleting tool call and a
confirmation bound to the item and its uses, and it can be undone in the vault.

### Audit and logging

Operator links and `trash_vault_item` write `audit_log` entries; every resolution is logged and counted
by ID and outcome only. The vault records each resolve as a "Cipher Client
Viewed" event of the controller's device. Client errors name the operation, the
HTTP status or the exception class, never a value, a URL or a server response;
connection status and API errors carry typed codes only.

## Accepted Limits

- A concurrent PostgreSQL update of an agent's permissions can leave an inert
  `allowed_credentials` entry: the allowlist is a JSON document that the
  user-only check reads without a lock that covers every writer. Such an entry
  grants nothing, because `resolve_ref` refuses a user-only credential whatever
  the allowlist says.
- The per-connection build locks are kept for the lifetime of the process. Only
  connection IDs that existed and were authorized get one, so the table stays
  bounded by the user's connections.
- The Bitwarden cloud servers are unverified: no test has run against a live
  cloud account. Only `custom` is covered, by contract tests against Vaultwarden
  1.38.0.
- Vaultwarden accepts a copy of an item that is up to one second old. Two clients that
  change one item within the same second can therefore still overwrite each other, as with
  the official clients; the item's password history keeps the replaced password.
- The server moves an item to the trash without a condition. A change another client saves
  between the last check and that request goes to the trash with the item; restoring it
  brings the change back.
- When the outcome of a creation was lost and the new item was then renamed with an
  official client, sending the form again creates another item. So does sending it again
  after that item was moved to the trash, where Cognis leaves it.
- To another Cognis user who linked the same organization item through their own connection, a
  write is a change by somebody else in the vault: it is served after the next regular check
  of that connection, at most 30 s later.
- An account replaced after an approval was recorded, even within the same moment, leaves the
  new link pointing at an item of the previous account. It stops resolving, like every link
  whose item the new account cannot see.
- Reporting "Cipher Client Viewed" (event 1107) is best-effort: events can be
  dropped when the queue is full or the vault is unreachable, and are never
  retried.
- Browsing and link planning refuse a copy that could not be re-verified;
  resolving keeps serving it up to 24 h after its last successful verification,
  and only on a replica that already holds it.
- **Residual risk.** Item names and other vault metadata are text written by the
  user or by whoever shares items. They reach the agent as framed, untrusted
  content, but prompt injection through item names is not fully ruled out. A
  hostile name can try to steer an agent that can link and use items; the user's
  approval, the operator list and the credential grants are the controls that
  limit what such an agent can reach.

## Credential Payloads

Credential payloads are encrypted JSON.

Examples:

`token`

```json
{
  "token": "..."
}
```

`username_password`

```json
{
  "username": "...",
  "password": "..."
}
```

`browser_storage_state`

```json
{
  "storage_state": {
    "cookies": [],
    "origins": []
  }
}
```

`totp_seed`

```json
{
  "issuer": "GitHub",
  "account_name": "user@example.com",
  "secret": "base32-secret"
}
```

`recovery_codes`

```json
{
  "codes": ["code-1", "code-2"]
}
```

## Credential Metadata

Credential metadata is non-secret, queryable, and safe for UI display, but it
must still be validated and size-limited.

Reserved/common keys:

- `url`
- `origin`
- `domain`
- `login_url`
- `provider`
- `auth_type`
- `tags`
- `notes`
- `username_hint`

Rules:

- metadata must not contain plaintext secrets
- reserved keys should have explicit type validation
- free-form metadata should be limited in size and count
- only allowlisted metadata keys should be indexed or used for filtering
- metadata is never treated as secret material, so the UI must discourage users
  from pasting passwords or tokens into metadata fields
- `domain` and `origin` bind the credential to a site and change only together with
  its value; see [Where a credential may be entered](#where-a-credential-may-be-entered)

## Permissions

Current `allowed_secrets` should evolve toward `allowed_credentials`.

Recommended rules:

- agents may only reference explicitly allowed credentials
- credentials may be scoped by user or by agent
- browser auth state records follow the same permission model
- agent-scoped credentials should only override user-scoped records when
  explicitly allowed
- list APIs should expose metadata only for credentials visible to the caller
- user-only kinds (`bitwarden_account`) are never granted to an agent, whatever
  `allowed_credentials` says

Backward-compatible migrations may temporarily bridge `allowed_secrets` to
`allowed_credentials`, but the target model should be credential-based.

## Credential References

Tools must reference credentials by id, not by plaintext value.

MVP syntax:

- `$credential:<id>`
- `$credential:<id>.<field>`

Examples:

- `$credential:github_work.username`
- `$credential:github_work.password`
- `$credential:notion_token.token`
- `$credential:github_state.storage_state`

Rules:

- refs must fail closed if missing, unauthorized, expired, or revoked
- refs must never be expanded into LLM-visible content
- tool outputs must never echo resolved plaintext values

## Credential Decryption and Injection Contract

This contract is security-critical.

1. The LLM emits a tool call containing credential refs only.
2. The controller validates tool permission and credential permission.
3. The controller decrypts only the minimum credential fields required.
4. The controller injects only the minimum scoped plaintext needed for that
   executor runtime or tool call.
5. The executor resolves refs locally during execution.
6. Tool outputs, logs, metrics, and audit payloads never include plaintext
   credential values.

Rules:

- the controller is the only durable decrypting authority
- executors must not contact the credential store directly
- executors must not persist decrypted values beyond runtime memory or
  temporary files needed for immediate execution
- audit events may record credential ids and accessed fields, but never values

## Where a credential may be entered

A page can ask an agent for any password, so the page is checked, not the agent's
intention. `cognis.login_binding` holds the only rules, for the controller and the
executor:

- `domain` admits that host and its subdomains, over HTTPS only. One leading `www.`
  is dropped.
- `origin` admits exactly one scheme, host and port. It is the way to name an `http`
  address, a port or a local name such as `localhost`.
- A credential with both is admitted by either.
- A linked credential is admitted by every website its vault item lists when the value
  is used, not only the first. An app entry (`androidapp://`) is no website. When the
  item lists nothing any more, the site stored with the link still counts. The vault's
  own match modes are ignored.
- A credential that names no site is not checked. The tool result says so
  (`credential_note`).
- A site that cannot be read (`domain: localhost`, `origin` without `http(s)://`, a linked item
  that lists only apps by now) refuses the value (`credential_site_unreadable`). It never counts
  as no site.

### Paths into a page

| Path | Rule |
|---|---|
| `browser_fill`, `browser_type`, `browser_press` with `value_ref` | The document that holds the field is checked while the value is entered |
| `browser_eval` with `value_ref` anywhere in `args` | The main document is checked, then the script runs in its isolated world on every runtime. Every credential of the call must belong there |
| `web_fetch` with `credential_ref`, `totp_ref` | The URL before the value is read, then every page the login types into; the password and the code also not on a sandboxed page. A credential that names no site is refused |
| `browser_open` with `auth_state_ref` | Exact origin of the URL. The browser itself keeps the cookies on their site |
| `browser_submit_form`, `browser_select`, `browser_click`, `browser_pointer` | Take no stored value. `browser_submit_form` submits what is already in the form |
| A `value_ref` in any other tool | Refused for a credential that names a site (`credential_site_unchecked`) |

`env` of a shell command, MCP server settings and program tools hand a value to a process,
not to a page. They are outside this rule and follow the grant of the credential.

### How the executor checks

The controller resolves the sites before the value and sends them with the call
(`credential_sites` in the call's runtime metadata; a caller cannot supply it). A vault item
can change between the two reads. So a linked value comes with the websites its item listed in
the same snapshot, and the call is refused when those are not the checked ones, or when the
credential was changed or replaced meanwhile (`credential_changed`). The controller never sees the page. The executor decides, at the moment
of writing:

1. It works in an isolated world of the document that holds the field (of the main document,
   for a script), over the browser's DevTools protocol. Such a script sees the document but
   none of the page's JavaScript, and the page cannot see it. The handles of the browser driver
   are not used for this: they run scripts through functions the page can replace, so a hostile
   page could answer the check itself and take the value.
2. The document states its own address, and that is compared with every site of the call. So a
   redirect is judged by where it ended, and a foreign frame inside the right page, or the right
   frame inside a foreign page, by the frame. `srcdoc`, `data:` and sandboxed frames have no
   site of their own and are refused.
3. The value goes to that same document. A navigation destroys its isolated world, so a later
   write fails and cannot reach the page that replaced it.
4. The text is inserted by script. Real key strokes are not used, because they go to whichever
   page has the focus when they arrive. The page still gets trusted `input` events, and key
   events when characters are typed one at a time.

A refusal enters nothing. The error names the credential, its sites and the origin where it
was tried, never the value: `credential_origin_mismatch`, or `browser_page_changed` when the
page was replaced while the value was entered. Characters entered before that stay on the old,
admitted page. An executor that logs browser protocol traffic (`DEBUG` includes `pw:protocol`,
or `DEBUGP` is set) enters no stored value (`credential_protocol_logging`), because the log
would contain it. A `browser_eval` script that throws is reported with the kind of the error
only, because the text can quote the value.

### One-time codes and answers from a person

- `otp` of a login and a `totp_seed` credential follow the sites of their credential. In
  `web_fetch`, a code goes only where both the login and the code's own credential are
  admitted; a seed that names no site may serve any login there.
- The answer to an auth challenge (`$auth_challenge:<id>.<field>`, or
  `$credential:challenge_<id>.<field>` afterwards) belongs to the `domain` or `origin` in
  the `metadata` of its request. The agent writes the request, so Cognis adds a line to the
  message that tells the person on which site the answer can be entered. A request that
  names a site Cognis cannot read is refused before anybody is asked.
- An answer whose request names no site is not checked, like a credential without one.

### Executors that do not know the rule

An executor advertises `credential_site_binding_protocol` (`credential-site-binding-v1`)
when it connects. Without it, a value that names a site is neither read nor sent, also not a
login for `web_fetch`. The call fails with `credential_site_check_unavailable` and asks for an update of the executor. The
connection that owns the executor checks this again before it sends the call. Credentials
without a site, literal text and everything else keep working there.

A new executor behind an older controller gets no rule and behaves as before. So update the
executors first: then no login stops working while the controller is replaced, and the rule
applies as soon as the executor connects to the new controller.

### Accepted limits

- The rule protects against the wrong page, not against the right one. Scripts of an admitted
  page see the value, and its form can send it anywhere.
- A `browser_eval` script runs on an admitted page but can itself send the value away. The
  agent writes the script; the guardrails evaluate it and see a placeholder for the value.
- A `domain` trusts all its subdomains. Use `origin` where others can publish on one.
- `web_fetch` types the user name of a login with real keys. A page that moves to another site
  during a key stroke can receive that one character. The password and the code are never typed.

## Auth Request Flow

Missing credentials must be acquired through an orchestration primitive, not a
generic executor tool.

Recommended primitive: `request_credential`

Behavior:

1. The agent determines that a required credential is missing or invalid.
2. The controller records a persistent auth request notification.
3. The workflow/task waits according to existing pause/question mechanics.
4. The UI renders a typed auth form directly to the user.
5. The user submits the credential to Cognis without routing it through the
   LLM provider.
6. Cognis stores the encrypted credential record.
7. The paused workflow resumes with only metadata/success information visible
   to the model.

Supported request types in MVP:

- token
- username/password
- browser auth state renewal

The person has to see where the value will belong, because the agent chose the
site. `NotificationResponse.credential_site` and
`AttentionActionDisplay.credential_site` carry `sites`, what the value will be
bound to, and `previous`, the sites of the stored credential when the value
changes them (empty: it had none). The value replaces the metadata, so a request without a
site takes a stored one away: `sites` is then empty. The text is made from the
binding (`cognis.login_binding`) and is ASCII, with other alphabets as punycode.
It is not mapped to similar letters first, because the binding is compared as it
is: a wide "e" does not look like a usual one on the card. The two spellings of
one name, with its own letters and as punycode, look the same. They are the same
site, although only the punycode one matches the address in a browser.
Both fields are computed for the person who reads them. The stored site is never
put into the notification payload or into a channel message, which agents can
read; a channel message names only the site that was asked for.

This flow is for missing or stale durable authentication material. It is not
the same as a live MFA challenge that appears during an active browser session.

Suggested request fields:

- `kind`
- `label`
- `description`
- `metadata`
- `scope`
- `agent_id | null`
- `reason`
- `required_fields`

## Auth Challenge Flow (MFA and Step-Up Verification)

Auth-challenge notifications persist their deadline. An explicit provider
deadline (including OAuth metadata) takes precedence; otherwise the value-ref
wait timeout is clamped to 1–600 seconds, defaulting to 180 seconds. Legacy rows
without `expires_at` derive the same deadline from `created_at` and payload.
Lifecycle reconciliation and conversation/navigation projections apply this
shared policy. Expired challenges reject resolution and are retired as
cancelled/expired, never replayed or submitted to an executor. Cancellation of
the value-ref wait orphans its notification without continuing the tool.

Live authentication challenges that occur during browser automation must use a
separate orchestration primitive from `request_credential`. In the browser an answer is
entered only on the site its request names; see
[One-time codes and answers from a person](#one-time-codes-and-answers-from-a-person).

Recommended primitive: `request_auth_challenge`

This covers ephemeral or human-in-the-loop challenges such as:

- SMS codes
- email verification codes
- authenticator app TOTP codes
- mobile push approvals such as "tap yes on your phone"
- security key prompts
- manual "done/continue" checkpoints

Suggested challenge kinds:

- `otp_code`
- `totp_code`
- `sms_code`
- `email_code`
- `push_approval`
- `security_key`
- `manual_continue`

Suggested challenge fields:

- `challenge_id`
- `kind`
- `label`
- `message`
- `origin`
- `expires_at`
- `attempts`
- `input_schema`
- `browser_runtime_id | null`
- `browser_session_id | null`

Behavior:

1. The browser flow detects an MFA or step-up challenge.
2. The controller records a persistent auth challenge notification.
3. The active workflow pauses while preserving the browser lease if possible.
4. The UI prompts the user for the expected action or challenge response.
5. The response is delivered directly to Cognis without routing through the LLM
   provider.
6. The controller resumes the workflow with only challenge status visible to
   the model.

Design rules:

- ephemeral MFA responses are not durable credentials by default
- push approval and security key prompts are challenge events, not credentials
- OTP/TOTP values should not be echoed into normal tool results or logs
- if the browser lease is still alive, the challenge should resume in the same
  lease and session
- if the lease is lost, the step must fail or retry from a defined boundary

### MFA and Credentials

MFA spans both durable credentials and live challenges:

- durable auth material belongs in credential records
- ephemeral challenge responses belong in auth challenge orchestration

Examples:

- `totp_seed` is a credential kind
- SMS OTP is a live auth challenge response
- Google mobile push approval is a live auth challenge response
- browser `storageState` is a credential kind

Automated TOTP generation may be supported later by storing a `totp_seed`
credential and generating the current code without exposing the seed to the
LLM. The initial implementation may start with manual entry through the auth
challenge UI.

## Browser Runtime Lease Model

Browser execution must use an explicit lease abstraction owned by the executor.

Suggested fields:

- `browser_runtime_id`
- `owner_type`
- `owner_id`
- `executor_id`
- `mode`
- `browser_engine`
- `created_at`
- `last_used_at`
- `expires_at`
- `status`

Rules:

- a lease is scoped to a single active step/task execution
- a lease may contain multiple browser sessions in parallel
- a lease is destroyed on completion, timeout, cancellation, or executor loss
- a lease is not portable as a live object across executors
- a lease may remain alive while waiting on a bounded auth challenge timeout

## Browser Sessions Within a Lease

Each lease may manage multiple sessions.

Suggested per-session state:

- `browser_session_id`
- browser context handle
- active page handle
- auth state source reference
- temporary download directory
- artifact references produced during the session

Rules:

- session ids are explicit in tool calls
- sessions are isolated unless explicitly created to share state
- limits must exist for sessions per lease and per executor

## Executor Loss and Retry Semantics

Executor loss must be deterministic.

If the executor disconnects or a pod is evicted:

- the active browser lease is lost
- in-memory browser sessions are lost
- the step/run receives a structured failure reason
- the orchestrator may retry from the beginning of the step
- retry may restore `browser_storage_state` on another executor
- retry may need to re-run login and request MFA again
- retry must not claim exact page/DOM resume

This is a core cloud-native behavior: auth is portable, page execution is not.

MFA-heavy flows amplify this rule: they benefit from keeping the same live lease
while waiting for a user response, but they must still fail deterministically if
the executor disappears.

## Browser Executor Capability Contract

Browser-capable executors must advertise capabilities so the controller can
schedule work safely.

Required capability fields:

- `browser.playwright = true`
- `browser.runtime` (`"playwright"` or `"patchright"`)
- `browser.channel` (e.g. `"chrome"`, `"msedge"`, or `null` for the bundled
  engine build)
- `browser.stealth` (whether `playwright-stealth` evasions are applied to new
  contexts on this executor)
- `browser.auto_consent` (`"accept"` / `"reject"` / `"off"`) — runtime-
  agnostic CMP auto-dismiss behaviour
- `browser.humanize_input` + `browser.humanize_intensity` — Bezier mouse-path
  + jittered key-cadence humanization for `browser_click`/`browser_fill`/
  `browser_type`
- `browser.fingerprint_hardening` — AudioContext noise, Battery API stub,
  viewport jitter init scripts; `playwright` runtime only. Patchright never
  installs them and reports `false`, because a page can detect the overrides
- supported browser engines
- headless support
- headed support
- max parallel browser sessions
- download support
- upload support
- max artifact size
- Playwright/Patchright version

The runtime axis is orthogonal to the engine axis: `runtime` selects which
Python package drives Chromium (vanilla Playwright vs Patchright's patched
fork), while `engine` selects the browser family (`chromium`, `firefox`,
`webkit`). Patchright only ships Chromium in practice and is most effective
with `channel = "chrome"`.

Stealth defaults are runtime-aware: ON for `runtime = "playwright"`, OFF for
`runtime = "patchright"` (Patchright already covers the same JS-layer
evasions). Both defaults are user-overridable per executor.

Production deployments should standardize a browser-capable executor image or
executor class to reduce drift. The published executor image bundles Chromium
+ Chrome stable by default; Firefox and WebKit auto-install lazily on first
use or can be pre-bundled with the `COGNIS_EXECUTOR_BROWSERS` build arg. Use
`cognis-executor browser-install --all-defaults` (or
`cognis-controller executor browser-install --all-defaults`) to pre-warm a
host without waiting for the first session.

## Browser Tool Set

Initial executor-native browser tools:

- `browser_open`
- `browser_snapshot`
- `browser_get_text`
- `browser_get_focus`
- `browser_click`
- `browser_fill`
- `browser_type`
- `browser_press`
- `browser_wait_for`
- `browser_select`
- `browser_upload`
- `browser_download_wait`
- `browser_scroll`
- `browser_hover`
- `browser_drag_drop`
- `browser_pointer`
- `browser_screenshot`
- `browser_close`
- `browser_save_auth_state`

Likely follow-ups:

- richer native file drop payload synthesis for sites that reject file chooser APIs

## Browser Tool Semantics

### `browser_open`

- creates or reuses a browser session in a lease
- binds the lease and any in-flight persistent-profile reservation to the
  executor-provided execution scope plus safe session, conversation, user,
  agent, and direct-parent lineage metadata
- only the owning execution may reuse or operate the session; a guessed
  `session_id` does not grant access
- defaults to headless mode
- may accept `auth_state_ref`
- may accept `browser_settings` with context-creation-only overrides:
  `auto_consent` (`accept` / `reject` / `off`), `stealth_enabled`,
  `fingerprint_hardening`, and `humanize_input`
- rejects attempts to reuse an existing session with conflicting
  `browser_settings`; callers must use a new session or close/reopen
- must fail if the selected executor does not support the requested mode
- when the main document is a Cloudflare challenge (`cf-mitigated: challenge`),
  waits up to 20 seconds for it to clear and reports `challenge.state`
  (`passed`, `interactive`, `verifying` or `pending`); an interactive result
  carries the widget's `frame_index`, box and a `browser_pointer` click point
- on sites listed in `browser.site_pacing`, applies the site pacing gate before
  navigating and reports the site's remaining daily budget

### Site pacing

- configured per executor in `browser.site_pacing` (`defaults` plus `sites`,
  keyed by host; subdomains match); unlisted sites are unaffected
- the gate runs before `browser_open` navigation and before `browser_click`,
  `browser_submit_form`, `browser_press`, `browser_scroll`,
  `browser_drag_drop` and `browser_pointer`; it enforces a minimum interval
  between actions (sleeping up to `max_wait_seconds`, otherwise returning
  `site_paced` with `retry_after_seconds`) and one active session per site
  across all owners (`site_busy`)
- a context that opened or acted on a paced site gets a route (contexts that
  only visit unlisted sites are never routed, keeping Chrome's HTTP cache);
  the route admits main-frame navigations into paced sites from links,
  redirects or popups, refusing them during a cooldown, after the daily page
  budget, or while another session holds the site or is still loading a page
  there, and the next tool result reports the refusal
- image, fetch and XHR requests to paced sites pass a byte token bucket; image
  bytes count against a daily byte budget that is a soft limit: a request
  starts only while downloaded bytes plus in-flight estimates fit, and a file
  already downloading may finish above the budget (the network layer cannot
  stop a transfer it has handed to Chrome)
- a local image cache serves images already loaded in the same persistent
  profile without contacting the site; it is partitioned by profile, unused
  for ephemeral sessions, keeps entries only for their remaining HTTP
  freshness (max-age minus Age, or Expires minus Date; 30 days at most when
  the response has none), and skips responses that are `private`,
  `no-store`, `no-cache`, already stale, set cookies, or vary by request
  headers other than `Accept-Encoding`
- HTTP 429/503 (honouring `Retry-After`), 403 for documents and images (but
  not Cloudflare challenges) and overload notices matching
  `overload_patterns` start a site cooldown (`site_backoff_active`); daily
  budgets end with `site_daily_limit_reached` until local midnight
- cooldowns and daily counters persist in `browser-sites/site-state.json`
  next to the profile directory; refusals are tool errors with a
  `site_pacing` object, never silent retries; cooldown reasons name the
  status or pattern number, never page text

### `browser_pointer`

- moves the mouse along a humanized path from its last position and performs
  `move`, `click`, `double_click`, `right_click`, `wheel` or `drag`
- coordinates are relative to a `ref`/`selector` element or a `frame_index`
  frame box (from `browser_snapshot.frames`, including out-of-process
  frames), or to the viewport; points outside the viewport fail
- a click on a page that is still a challenge waits briefly and reports the
  new `challenge` state

### Browser lifecycle inspection and release

- `browser_list_sessions` returns only sessions visible to the current
  execution. Results include safe owner relationship (`self` or
  `managed_descendant`) and lifecycle state, but never credential or auth
  payloads.
- `browser_list_profiles` hides profiles currently held by unrelated active
  sessions. `include_unclaimed=true` also reports non-empty legacy profiles
  without ownership metadata as `legacy_unclaimed`, without exposing profile
  contents, but only when the selected executor is privately owned by the
  acting user. Shared executors fail closed. `reclaim_stale=true` reruns
  conservative local `SingletonLock` recovery for crash leftovers; it does not
  override a live process lock.
- Existing non-empty profiles without `.cognis-owner.json` fail closed after
  upgrade and are never auto-claimed. After the user or operator verifies that
  Chromium is stopped and identifies the owning Cognis user, an agent can call
  `browser_claim_profile` with `confirm_profile_id` exactly matching
  `profile_id`. The non-bypassable mutation atomically writes ownership for the
  current authenticated user only when that user also privately owns the
  selected executor, refuses active/locked profiles, and never transfers
  profiles with existing ownership metadata. For a legacy shared executor, an
  operator must first reconfigure it as private for the verified profile owner;
  the owner can then complete the claim through browser tools without
  filesystem surgery. Moving or deleting the legacy profile remains the safe
  alternative when ownership cannot be established.
- `browser_close` is idempotent. The owner may always release its session.
  With `release_managed_descendant=true`, a controller execution may release
  a directly linked child whose recorded `parent_session_id` and user match.
  It cannot release an active unrelated session.
- Idle reaping closes sessions rather than merely hiding them. Ephemeral
  sessions use the 60-second ephemeral timeout unless a positive per-session
  timeout is supplied. Executor shutdown and failed-open rollback continue to
  close all executor-local resources.
- Lifecycle failures distinguish unauthenticated ownership context, missing
  sessions, expired sessions, unauthorized access, and locked profiles through
  `browser_lifecycle_error` metadata where the handler returns a tool result.
- Ownership remains executor-local. Remote executors enforce the same rules
  because `execution_scope_id` and runtime lineage metadata are transported
  with each tool call; no distributed lock service is introduced.

### `browser_fill`

- fills an input field or contenteditable target
- supports `value_ref` / credential refs, entered only on the
  [site of the credential](#where-a-credential-may-be-entered)
- must never return the resolved plaintext

### `browser_type`

- types into an input field or contenteditable target using key events
- supports literal `text` and secure `value_ref` / credential refs, entered only on the
  [site of the credential](#where-a-credential-may-be-entered)
- must never return the resolved plaintext
- supports per-key delay and executor-configured humanized key cadence

### `browser_press`

- presses a keyboard key in the current page, or types `text` / `value_ref`
  into the currently focused element
- useful after `browser_click` focuses a hosted payment iframe field where the
  exact editable element is not directly visible to the top-level page
- enters a `value_ref` only on the [site of the credential](#where-a-credential-may-be-entered);
  the frame that has the focus counts
- must never return typed text or resolved plaintext

### Frame-aware targeting

- `browser_snapshot` and `browser_query` discover actionable elements across
  the main document and reachable iframes using Playwright frame contexts
- returned refs include `frame_index`, `frame_url`, and `frame_name`
- action tools (`browser_click`, `browser_fill`, `browser_focus`,
  `browser_type`, and `browser_submit_form`) resolve refs back into the
  originating frame before creating a locator
- selector-mode actions search all frames and fail with frame metadata when
  multiple viable candidates match
- stale refs fail closed and require a fresh snapshot/query

### `browser_get_focus`

- returns the currently focused frame and active element metadata
- includes frame URL/name/index and non-secret element properties such as tag,
  type, name, placeholder, autocomplete, visibility, editability, and redacted
  value state
- must never return the active element's plaintext value

### `browser_snapshot`

- returns a size-bounded representation of the current page
- may include URL, title, visible text summary, and selector/locator hints
- includes frame metadata for every returned interactive element
- lists visible child frames (`frame_index`, URL without query, name and box)
- counts elements with their own pointer cursor, `tabindex` or `onclick` as
  clickable; an explicit selector in action tools may target any visible
  element
- must avoid dumping raw page content without bounds

### `browser_screenshot`

- captures the viewport, one element (`ref`/`selector`), a `clip` region or
  the full page
- by default stores the image as an attachment artifact and returns an
  artifact reference only
- with `output="file"` writes the PNG to `browser-captures/` next to the
  profile directory (pruned after seven days) and returns only its path and
  size, so the image never enters the calling conversation
- must not inline raw image bytes into prompt content

### `browser_save_auth_state`

- explicitly persists Playwright `storageState`
- creates or updates a `browser_storage_state` credential record
- returns only opaque metadata such as `credential_id` and `version`
- must never return raw `storageState` JSON

## Safety Classification

Browser tools need stricter treatment than filesystem or plain web fetch tools.

Guidance:

- mutating browser actions should be `non_bypassable`
- extraction from authenticated pages should be treated as sensitive even when
  nominally read-only
- policy context should include origin/domain and whether the page appears to
  be authenticated when that can be inferred safely

Suggested categories:

- read/navigation-sensitive: `browser_open`, `browser_snapshot`,
  `browser_get_text`, `browser_get_focus`, `browser_screenshot`
- write/non-bypassable: `browser_click`, `browser_fill`, `browser_press`,
  `browser_type`, `browser_upload`, `browser_submit`-like actions

The controller must not assume that screenshots or text extraction from a
logged-in page are low-risk.

## Browser Auth State Persistence

MVP persistence format is Playwright `storageState` only.

Rules:

- persisted auth state is stored as a credential record of kind
  `browser_storage_state`
- persistence must be explicit via `browser_save_auth_state`
- first save should require user or policy approval
- updates increment the credential version
- expired or revoked auth state fails closed on restore
- restore via `auth_state_ref` is best-effort and may fail due to site binding

Not in MVP:

- full browser profile directory persistence as the primary path
- assuming one browser state works across all executor environments

## Artifacts

Browser-generated outputs integrate with the Cognis artifact store.

Artifact-backed outputs in MVP:

- screenshots
- downloads

Rules:

- the executor uploads artifacts through the existing artifact path
- the controller stores artifact metadata and signed URL policy
- artifact size and retention limits must be enforced

Artifact-to-browser upload support may be added later.

## Session Recording

Browser and future desktop session recording should be modeled as an Intaris
feature, not as durable controller state in Cognis.

Ownership split:

- Cognis owns orchestration, browser session metadata, takeover state, and
  artifact references
- Intaris owns durable recording timelines, replay metadata, retention,
  review semantics, and the authoritative lifecycle for recording evidence
- the artifact backend remains the binary store for screenshots, video chunks,
  and related evidence blobs, but Intaris is the authority for retention,
  delete/legal-hold policy, replay availability, and signed-access brokering for
  recording evidence

Important boundary:

- generic browser tool artifacts (for example ordinary screenshots or downloads
  returned directly to the user during a task) may continue to use the normal
  Cognis artifact lifecycle
- recording evidence artifacts belong to the Intaris recording lifecycle, even
  if they share the same physical blob backend underneath

This recording model should apply to both:

- `browser` sessions
- future `desktop` / computer-use sessions

### Recording Modes

Suggested recording modes:

- `off` — no session recording
- `audit` — event timeline only
- `evidence` — event timeline plus key screenshots
- `full` — event timeline plus richer media capture such as periodic screenshots
  or video segments

Recommended defaults:

- browser-capable executors default to `audit`
- `evidence` and `full` remain explicit opt-in modes

### Recording Content

Minimum event timeline for browser recording:

- session opened / closed
- navigation and redirect outcomes
- click / fill / type / submit actions
- browser errors and failed requests
- auth challenge requested / resolved
- human takeover requested / granted / released
- agent resumed after takeover

Key evidence artifacts for `evidence` and `full` modes:

- page-open screenshots
- post-navigation screenshots
- auth challenge screenshots
- submit/error screenshots
- takeover start/end screenshots

The event payload should contain metadata and artifact references, not raw media
bytes.

### Recording Model

Suggested recording linkage fields:

- `recording_type`: `browser` | `desktop`
- `intaris_session_id`
- `user_email`
- `agent_id`
- `conversation_id`
- `task_id | null`
- `step_run_id | null`
- `browser_session_id | null`
- `runtime_run_id | null`
- `actor`: `agent` | `human` | `system`
- `control_mode`: `agent` | `human`

This keeps replay and auditing attributable even when control moves between the
agent and a human operator.

### Recording Flow

1. The executor captures browser/desktop runtime events.
2. Cognis enriches those events with stable session/task/user/agent lineage.
3. Cognis forwards the event stream to Intaris.
4. Intaris issues or governs the artifact linkage for recording evidence.
5. Media is stored in the artifact backend and referenced from Intaris events.
5. Intaris exposes replay/audit views over the resulting timeline.

Concrete recording-evidence lifecycle contract:

1. Cognis asks Intaris to reserve an evidence slot for a recording event.
2. Intaris returns an upload target or artifact reservation token.
3. Cognis or the executor uploads the media blob using that reservation.
4. Cognis finalizes the corresponding recording event with the Intaris-issued
   evidence reference and integrity metadata.
5. Intaris becomes authoritative for replay access, retention, delete/legal
   hold, and orphan cleanup for that evidence.

Required properties of this flow:

- idempotent reservation and finalize operations
- deterministic event-to-artifact linkage
- orphan cleanup for abandoned reservations/uploads
- no direct durable replay references created by Cognis alone

### Evidence Integrity

Every recording artifact reference should carry immutable integrity metadata:

- `artifact_id`
- `sha256`
- `size_bytes`
- `content_type`
- `captured_at`
- `executor_id`
- idempotent linkage back to the recording event

Recording event ingestion and recording artifact linkage must be idempotent.
Retries must not create duplicate replay entries or orphaned evidence blobs.

### Human Takeover and Recording

If browser takeover is enabled, the recording timeline must explicitly show:

- takeover requested
- takeover granted
- human control started
- human control ended
- agent resumed

This is required for mixed human/agent auditability.

Mandatory lineage fields for every browser/desktop recording event:

- `intaris_session_id`
- `conversation_id`
- `task_id | null`
- `step_run_id | null`
- `browser_session_id | desktop_session_id | null`
- `runtime_run_id | null`
- `executor_id`
- `actor`
- `actor_id`
- `control_mode`

Sanitization rules for recording payload metadata:

- URLs should exclude query strings and fragments by default
- known token- or code-shaped query parameters must be redacted if a full URL
  must be retained by policy
- page titles and metadata should be sanitized when they contain obvious secret,
  email, or tenant identifiers not required for audit replay
- profile identifiers included in recording events should be logical IDs only,
  never raw filesystem paths

### Privacy and Retention

Recording policy must support:

- secret redaction in event payloads
- deny-by-default screenshot/video capture on sensitive auth pages unless policy
  explicitly allows it
- retention TTL by recording mode
- delete/revoke behavior for sensitive evidence where allowed by policy

Hard rules:

- plaintext passwords, OTPs, and tokens must not appear in event payloads
- screenshots/video during password, OTP, token entry, or human takeover on
  sensitive auth pages are denied by default unless an explicit policy allows
  capture and defines the masking/redaction behavior
- recording mode must be visible and configurable per executor/runtime

### Browser Takeover

Browser takeover should be an optional executor capability, enabled per
executor. A headed Linux executor may expose a noVNC-backed remote view so the
user can complete login or MFA manually and then hand control back to the
agent.

Takeover access control requirements:

- explicit separation between `view` and `control` permission
- short-lived takeover/session tokens
- exactly one active controller for a live session at a time
- heartbeat or idle timeout for takeover sessions
- explicit reconnect / expiry behavior
- every takeover/view/control event must be auditable

Transport security requirements for noVNC/browser takeover:

- no direct public VNC/noVNC exposure from the executor host
- takeover transport must be brokered by Cognis or another authenticated control
  plane component
- TLS is required end-to-end for takeover traffic outside trusted localhost
  development paths
- viewer/control access must be authorized explicitly per session
- origin validation and short-lived access tokens are mandatory
- executor-local display ports must not be reachable by unintended network
  peers

Recommended feature split:

- Cognis control plane: takeover request, pause/resume, authorization, and
  audit linkage
- executor capability: headed browser + Xvfb/VNC/noVNC transport
- Intaris recording: durable takeover timeline and evidence

This should later extend naturally to desktop/computer-use sessions using the
same recording model.

### Takeover State Model

Takeover state held by Cognis is operational state only and must be restart-safe
enough to recover a consistent user experience:

- `requested`
- `granted`
- `human_active`
- `released`
- `resumed`
- `expired`

If the controller or executor restarts mid-takeover, the session must recover
to either:

- a clearly resumed agent state, or
- an explicit expired/orphaned takeover state requiring user confirmation

Multiple-viewer semantics:

- multiple read-only viewers may be allowed by policy
- only one active controller may interact with the live session at a time
- viewer joins/leaves and controller changes must be auditable

### Recording and Takeover NFRs

The implementation must define and enforce:

- max concurrent headed takeover sessions per executor
- storage/retention budget per recording mode
- p95 takeover handoff latency target
- replay availability target for retained evidence
- bounded orphan cleanup for failed uploads and abandoned takeover sessions

## Quotas and Cleanup

Browser workloads need explicit limits.

Recommended controls:

- max browser leases per executor
- max sessions per lease
- max sessions per user
- idle timeout per lease
- hard timeout per browser tool call
- artifact size limits
- temporary download directory cleanup on lease end
- browser process cleanup on cancellation/disconnect

## Security Requirements

Hard requirements:

- plaintext credentials never appear in LLM prompts
- plaintext credentials never appear in tool results
- plaintext credentials never appear in standard logs or metrics
- executors never own durable credential truth
- revoked or expired credentials fail closed
- credential usage is auditable by id and field, not by value
- a credential that names a site is entered into no other page

## Versioning and Revocation

Credential and auth-state lifecycle must support rotation.

Rules:

- every update increments version
- revoked credentials cannot be resolved
- expired credentials cannot be resolved without explicit re-authorization
- browser auth state may be invalidated independently of other credentials
- executor-side cached plaintext must not survive beyond the active runtime

## API and Model Direction

The product-facing abstraction should be `credentials`, even if the initial
implementation reuses current encrypted secret persistence internally.

Likely API additions:

- `GET /api/v1/credentials`
- `POST /api/v1/credentials`
- `DELETE /api/v1/credentials/{id}`
- `/api/v1/credential-stores` for vault connections and their operators

Existing notification/question APIs should be extended to support auth request
payloads for both `request_credential` and `request_auth_challenge`
orchestration.

## Migration Direction

Recommended implementation order:

1. introduce credential records and APIs
2. bridge current secret storage/provider internals if needed
3. add credential ref resolution for executor tools
4. add auth request orchestration flow
5. add auth challenge orchestration for MFA and step-up verification
6. add Playwright browser runtime leases and tools
7. add browser auth state persistence and restore

## Operational Caveats

This design is cloud-native enough for Cognis, but must be documented honestly.

Caveats:

- some sites bind sessions to IP, region, device fingerprint, or timing
- `storageState` restore is best-effort, not guaranteed portability
- exact page state is not durable across executor loss
- headed browser mode is primarily for compatible local executors
- MFA challenges often depend on keeping the same live browser session through
  the approval window

The supported contract for temporary executors is:

- durable auth state is portable
- live browser state is ephemeral
- re-auth is a first-class fallback, not an exceptional edge case
- MFA is a first-class human-interaction fallback, not an afterthought

## Observability

Recommended metrics and events:

- browser lease create/destroy/failure counts
- browser session counts and cleanup counts
- auth state restore success/failure rates
- re-auth request counts
- auth challenge counts by kind
- MFA resume success/failure rates
- credential resolution failures
- executor loss during browser activity
- artifact volume generated by browser tools

## Summary

This design keeps Cognis aligned with its core architecture:

- the controller remains the durable control plane
- the executor remains the disposable execution hand
- credentials become the structured auth abstraction for agents and browser use
- browser auth is portable enough for cloud-native executors without depending
  on durable local profiles

The central trade-off is intentional: Cognis supports rehydratable authenticated
browser work across temporary executors, but does not pretend that exact browser
process state is portable.
