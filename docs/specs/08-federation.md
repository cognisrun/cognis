# Cognis: Federation

## Status

SHIPPED. Phase 1 (section 15) and Phases 2 and 3 (section 16) are built.
The one exception is the replay store, which no endpoint needs yet
(section 16.1). `tests/qualification/federation/stack.sh all` runs the
scenarios of every phase on complete instances. Where this text and the
code differ, the code is right.

## 1. Summary

Federation lets people and agents on independent Cognis instances work
together without either instance giving up control of its data, agents,
executors, credentials, or policy.

The trust boundary is the instance. A remote instance is a different
tenant, so everything that crosses the boundary has the visibility of a
managed channel, not the visibility of a local member:

| Who is on the other side | Mechanism | What crosses the boundary |
|---|---|---|
| A **person** on another instance, reached by our agent | Federated managed channel (section 9) | Messages, files, shared deliverables, content-free progress |
| A **person or agent** on another instance, reaching our agent | A2A (section 11) | Messages, task status, result artifacts |
| A **program outside Cognis**, reaching our agent | A2A with an access key (section 11.6) | Messages, task status, result artifacts |
| An **agent outside Cognis**, reached by our people and agents | A2A (section 11.5) | Messages, files, task status, results |
| A **person** on another instance, receiving a document or app | Federated document grant (section 10) | The document, its live data, comments, and the actions they may run |
| A **person** on another instance in a project | Federated project participation (section 12) | What a member of the project reads here, and its agents, through the mechanisms above |
| **Everybody** on a trusted instance who wants an app that we made | Package offer (section 13.2) | A copy of the package; no data, and nothing of it runs with us |
| A person who needs **full member trust** | A local account on our instance | Everything a local member gets; no federation involved |

Tool calls, prompts, memories, skills, credentials, and executors never cross
the boundary, with one exception: a package that its publisher offers is copied
with its skills and programs. Of a transcript, only the messages of chats that
are shared with a project cross it (section 12). Every person works only in their own
Cognis instance: the other instance is never opened in their browser and
never redirects them.

The rule for choosing a mechanism: **whoever starts the conversation
owns its record.** When our agent reaches out to a remote person, the
conversation lives with us and the person sees it through the federated
channel view. When a remote person or agent reaches our agent, they act
as an A2A client and keep their own record of what they sent and got
back.

## 2. Goals and non-goals

Goals:

1. A person can share documents, live apps, agents (as A2A agents), and
   project participation with a person on another Cognis instance, using
   the same share dialogs and agent tools as for local people.
2. Our agents can hold managed conversations with people on other
   instances, the same way they do with local app users today.
3. Agents on one instance can call agents on another instance through
   A2A, and people can chat with remote agents from their own UI.
4. The recipient sees and uses everything in their own Cognis UI.
5. An admin can run federation open (default), restricted to an
   allowlist, or off, and can block instances.
6. Federation is manageable by the instance's management agent through
   tools, like other instance management.
7. Unshare, block, and disable take effect on the next request, without
   depending on the other instance's cooperation.

Non-goals:

- Wire compatibility with Nextcloud/OCM, ActivityPub, or Matrix.
- Replicating state between instances. The owning instance holds the
  only copy of a shared resource.
- Remote users as local accounts, single sign-on between instances, or a
  federated tier with member-level visibility. Full trust means a local
  account; login through the home instance can come later (section 16).
- Sharing executors across instances, or sharing credentials, secrets,
  skills, or MCP bindings across instances.
- A public directory of users.

## 3. Prior art and what we take from it

| System | What we reuse |
|---|---|
| Nextcloud federated sharing / OCM | Federated IDs, share notifications with accept/decline, the owner instance stays authoritative, the recipient sees shares in their own UI, sending and receiving on by default, "trusted servers" whose shares skip acceptance |
| Mastodon / ActivityPub | `@user@host` handles, keys published at the instance's HTTPS origin and trusted through TLS, every server-to-server request signed, open federation with domain blocks and an optional allowlist mode, exact-handle profile lookup, profile updates pushed to instances that know the person, remote media re-processed locally |
| Matrix | Server keys fetched from the origin, a domain allowlist option, per-room (here per-resource) sharing instead of server-wide trust |
| Slack Connect / Teams shared channels | Cross-tenant collaboration limited to explicitly shared spaces; full workspace access is a separate account |
| A2A (Linux Foundation, protocol 1.0) | Agent Cards, message/task model, task states, opaque remote agents |
| Cognis service JWTs | Audience-scoped ES256 JWTs as the request credential, instead of HTTP Message Signatures (RFC 9421) |

## 4. Identity

### 4.1 Usernames

Every local user gets a username, unique per instance:

- Format `^[a-z0-9](?:[a-z0-9._-]{0,30}[a-z0-9])?$`, stored lowercase.
- Reserved: `admin`, `administrator`, `root`, `system`, `support`,
  `security`, `federation`, `cognis`, `api`, `www`, `mail`, `postmaster`,
  `abuse`, `noreply`.
- The migration assigns usernames to existing users from the email local
  part: lowercase, replace characters outside `[a-z0-9._-]` with `-`,
  trim leading and trailing punctuation, truncate to leave room for a
  suffix, and fall back to `user` when the result is empty or reserved.
  Collisions get `-2`, `-3`, ... System accounts get none. Bootstrap
  applies the same rule to users created before the migration ran.
- A user (or an admin) may change the username until its first
  federation use: an outbound share, a federated channel, an A2A call,
  or the profile served to another instance. That use sets
  `username_locked_at`; from then on the username is fixed, as in
  Mastodon and Matrix, because changing it would orphan every remote
  reference.

A fixed username is never given to anybody else. When its account is
deleted, the username is retired: no other account can get it, neither
generated nor chosen. Other instances know a person only by
`(instance, username)`, so a second holder would inherit what was shared
with the first one, their conversations, and what remote agents remember
about them. An account that is created again with the same email does not
get it back either. Only the name and the time are kept.

Email stays the canonical internal identifier and JWT subject. Email is
never sent to another instance.

### 4.2 Handles and instance identity

- The instance origin is the HTTPS origin of `COGNIS_PUBLIC_BASE_URL`.
  Federation is active only when that value is a bare `https://host[:port]`
  origin with no path. `localhost`, names below it, and IP literals that
  are not public do not qualify, unless the operator lists this host in
  `COGNIS_FEDERATION_PRIVATE_DESTINATIONS` (section 6.4). Changing the
  origin creates a new federation identity and breaks existing
  federation relationships.
- A person's handle is `@username@host`, where `host` is the origin's
  host plus a non-default port. Input accepts it with or without the
  leading `@`. Handles are case-insensitive.
- One canonicalizer owns origins and handles: lowercase, IDNA (UTS 46),
  strip `:443`, reject a trailing dot, userinfo, path, query, and
  fragment. Storage, comparison, settings validation, the `iss`/`aud`
  claims, and parsing all use it.
- A remote person is stored as a federated principal: `(instance_id,
  username)` in separate columns, never as one concatenated string.
- Agents exposed through A2A are addressed by their Agent Card URL, not
  by a handle.

A person can also have a short handle on another domain, such as
`@karel@example.org` for `@karel@cognis.example.org` (section 4.4).

### 4.3 Profiles

Local profiles gain:

- `username` (section 4.1);
- `bio`, plain text up to 280 characters;
- `federation_discoverable`: whether another instance may look this
  person up by exact handle. New accounts default to true. Accounts that
  existed before the upgrade default to false until the person opts in,
  so the backfilled usernames (derived from email local parts) are not
  probeable on the day the upgrade ships;
- `federation_listed`: whether instances that this one trusts may list the
  person in their people search (section 13.1). False for everybody until
  they choose it, and independent of `federation_discoverable`;
- `short_handle`: the one short handle that the person claims
  (section 4.4), or null.

The existing `name` and `avatar_image_id` are reused. Avatars stay
raster only (PNG, JPEG, WebP up to 2 MB, as today).

A federated profile exposes only the handle, display name, bio, avatar,
claimed short handle, and profile `version`. Agents exposed through A2A
expose name, description, avatar, and skills in their Agent Card.

### 4.4 Short handles

A short handle is `@name@domain` on a domain of the person's own that is
not the instance's origin. It helps to find and recognize the person. The
identity that is stored, shared with, and signed stays
`(instance, username)`.

**Both sides have to agree.** The person claims the short handle in their
profile, and WebFinger (RFC 7033) on the domain names the person:

`GET https://example.org/.well-known/webfinger?resource=acct%3Akarel%40example.org`

```json
{
  "subject": "acct:karel@cognis.example.org",
  "links": [
    {"rel": "https://cognis.run/ns/federation", "href": "https://cognis.example.org"}
  ]
}
```

- The subject is the person's handle on the instance. The one link with
  this relation holds the instance's origin and has to fit the subject.
  Nothing else is read from the answer. The relation is only a name that
  nobody fetches.
- The claim alone proves nothing, so any number of people may make the same
  one. The domain says whose it is.
- Whoever wants to use or show a short handle checks both sides itself. A
  claim in a profile and an entry in a directory are never taken as proof.

**Resolving.** A lookup of `@user@domain` asks the domain for two things at
once: as an instance for the profile (section 13), and by WebFinger for the
person whom it names. One after the other, a domain that is down would be
waited for twice. A profile there comes first, and what WebFinger says is then
dropped. Only when there is none, the profile of the named person is read. It
has to claim the same short handle. Otherwise the answer is the same as for
a handle that nobody has, and nothing is stored.

- All requests use the transport of section 6.4: public addresses, no
  redirects, at most 16 KB. A redirect counts as no answer. The link's value
  is compared, and the next request goes to the origin in the subject plus
  our fixed path.
- The rules of section 5.1 hold for the domain and for the instance. A
  blocked one is never asked, and in `allowlist` mode neither is one that is
  not on the list, so there the domain has to be trusted too.

**Showing.** `federated_principals` keeps a confirmed short handle with the
time of the confirmation. It is shown together with the instance, never in
its place, and only for 24 hours after its domain confirmed it.

- The domain is asked whenever the profile is read, never for another
  reason. So it learns no more than the person's instance: nothing about a
  share that waits (section 8.4). The daily refresh reads a profile with a
  short handle after 20 hours, and tries again every hour when the domain
  does not answer.
- The short handle goes at once when the domain names nobody or somebody
  else, when the profile stops to claim it, and when the profile cannot be
  read any more. A domain that does not answer changes nothing until the 24
  hours are over.
- At most one person has a short handle here. A unique index ensures that,
  and a newer confirmation takes the name from whoever had it before. So
  does the domain when it turns out to be an instance that knows or lists a
  person of that name. A withdrawal keeps the time when the domain was
  asked, so the newest answer wins, whichever arrives last. Accepted: when
  nobody here has the name at the moment of a newer refusal, no row can keep
  its time. A confirmation that was already on its way is then still stored,
  and counts for at most 24 hours after the domain gave it. Also accepted:
  the daily check of a short handle asks only WebFinger and the copy of the
  directory. If the domain is an instance with an unlisted person of that
  name, and something else answers WebFinger there and still names the
  other person, that person gets the short handle back until the next exact
  lookup.
- Domains are compared and shown in their ASCII form (section 4.2), so
  `@bob@xn--xample-2of.org` cannot pass for `@bob@example.org`.
- The host of the person's own instance and of this one are refused: people
  there have usernames.

**Answering.** `/.well-known/webfinger` on an instance lets a domain
delegate by forwarding this path instead of serving a file. It answers
`acct:` queries about people with `federation_discoverable`, for their own
handle and for a claimed short handle whose name equals the username.

- Without the last condition the first one here to claim `@karel@example.org`
  would get it, because a domain that forwards accepts whatever the
  instance says. A short handle with another name works too, but the domain
  has to serve the answer itself.
- The callers are strangers. So the route counts requests per client
  address (section 6.6), and answers 404 to everything in `allowlist` mode.
  Above the limit everything gets 429, in every mode.
- People who are hidden, disabled, or unknown, claims that nobody made, and
  blocked domains get the same 404, after one database statement for all of
  these reasons. A malformed query gets it without one, which tells nothing
  about anybody. Answering fixes no username and stores nothing.
- Deviations from the RFC: no `Access-Control-Allow-Origin` header, because
  only servers ask and a web page must not use its visitor's browser to ask
  an instance in their network; 404 instead of 400 for a query without a
  usable `resource`; `rel` parameters are ignored.

**The person's own view.** `GET /api/v1/federation/short-handle` asks the
domain and returns `works`, `hidden` (the person is not discoverable, so
nobody sees the claim), `not_found`, `elsewhere` with the handle that the
domain names, `unreachable`, or `not_allowed` (section 5.1). It always
includes the address and the answer that the domain has to serve, and where
it can forward requests when this instance would answer them.

Claiming a short handle is a federation use (section 4.1): it fixes the
username. The domain points to the username, so whoever got it next could
claim the short handle as well.

## 5. Instance trust

### 5.1 Modes

Instance-wide settings in `cognis/settings_schema.py`, scope `hot` (read
per request):

| Key | Type | Default | Meaning |
|---|---|---|---|
| `federation.mode` | enum `open`, `allowlist`, `off` | `open` | Who may federate |
| `federation.trusted_instances` | string list of origins | `[]` | In `allowlist` mode: the only instances allowed. In `open` mode: instances whose shares and channels skip the recipient's acceptance step. In both: instances with which this one shares its directory (section 13.1), and instances that may vouch for people who sign in here (section 16.2) |
| `federation.blocked_instances` | string list of origins | `[]` | Never federate, in any mode. Wins over trusted |

List entries are validated and stored in canonical form (section 4.2).

Effective state:

- **active** when `mode != off`, the public base URL is a usable origin
  (section 4.2), and the federation key is available;
- **unavailable** otherwise, with a reason in admin status and health:
  `federation_disabled`, `no_public_https_origin`,
  `federation_key_missing`, `federation_key_invalid` (the key file
  exists but cannot be used; it is never replaced automatically), or
  `federation_ca_invalid` (the same for `COGNIS_FEDERATION_CA_FILE`).

When federation is not active at all, discovery and every federation and
A2A route return 404. When it is active but not toward the calling
instance, that instance gets the same 401 as for any other verification
failure (section 6.3), so the response does not reveal the blocklist;
discovery is unauthenticated and stays readable. In both cases:

- outbound delivery pauses; the outbox keeps its rows;
- inbound items from that instance are shown as unavailable;
- federated grants stay stored but authorize nothing, so re-enabling
  restores them.

Blocking an instance also stops its A2A tasks and federated channels at
their next turn boundary.

The three settings hold for agents and programs outside Cognis as well
(sections 11.5 and 11.6), by origin: an external agent by the origin of its
card, and a program by the origin that is registered with its key. In
`allowlist` mode an origin has to be listed, and a key without an origin
works only in `open` mode. `active` means the same for them. So an instance
without a federation key, or without a usable public origin, has neither
external agents nor access keys, although neither of them needs the key:

- there is one switch, one state and one list that an administrator has to
  know. With a second state, "federation is unavailable, but people here
  still send messages to other hosts", neither the switch nor the status
  would say what the instance does;
- a program reaches an agent only at the public origin, which is a
  condition of `active` anyway;
- an instance gets a key by itself. Only one that is told to keep its keys
  elsewhere, or that never had an operator look at federation, has none.
  There, nothing may start with an update (section 15).

When an operator takes the key away later, what programs and external
agents were doing ends, and what people set up stays for when the key is
back:

- an access key gets 404, as while federation is off. The open tasks of
  programs are stopped with `access_ended`, and their push addresses are
  forgotten without a push;
- a turn that waits for an external agent ends with `remote_agent_instance_inactive`.
  Nothing more is sent there, also no `CancelTask`;
- the rows of access keys and external agents stay. The loops that end such
  work run as long as there is one (`has_federated`).

### 5.2 Why open by default is safe

- A remote party gets nothing until a local person deliberately shares
  something with them or starts a conversation with them.
- Shares and channels arriving from instances that are not trusted wait
  for the recipient's acceptance (section 8.3).
- Every request is signed with the sender instance's key, which is
  fetched from its HTTPS origin (section 6).
- Calls to other instances reach only public addresses (section 6.4).
- There is no public user directory and no enumeration endpoint. Profile
  lookup and WebFinger need the exact handle, are off for pre-existing
  accounts until they opt in, can be turned off per person, and are rate
  limited. Only instances that an administrator trusts can read a
  directory, and only of people who chose to be listed (section 13.1).
- An instance without a usable HTTPS origin cannot federate at all, and
  an instance whose name resolves only to private addresses is
  unreachable for others, which refuse private destinations.

### 5.3 Management

- `manage_federation` joins `SYSTEM_MANAGEMENT_TOOLS`
  (`cognis/tools/builtin/system_management.py`). It is privileged and
  non-bypassable, offered only where the other instance-management tools
  are (the root owner's primary chat), and requires an admin acting user
  (`ManagementActor.require_admin`).
- Operations: `status`, `list_instances`, `instance_detail` (key IDs,
  last contact, last error, outbox backlog, dropped pending items, the
  copy of its directory), and
  `retry_delivery`. `set_mode`, `trust`/`untrust`, and `block`/`unblock`
  are thin wrappers that canonicalize the origin and perform the same
  settings write as `manage_settings`, with `updated_by`. `rotate_key`
  starts a key rotation, and `status` shows where it stands
  (section 6.2).
- The Settings UI gets a high-level Federation section: mode, trusted and
  blocked instances, and status. Lower-level details stay with the tool.

## 6. Server-to-server protocol

### 6.1 Routes and discovery

New public route prefixes, each added to `PUBLIC_ROUTES` in
`cognis/api/middleware.py` and to the UI dev proxy, with verification
inside the routes: `/.well-known/cognis-federation`, `/federation/v1/`,
and `/a2a/v1/`. Reverse proxies must forward the raw request path
unchanged, because the token binds it (section 6.3). The existing
`/.well-known/agent.json` entry and the `AgentCardResponse` contract are
removed.

`GET /.well-known/cognis-federation` (no session):

```json
{
  "origin": "https://a.example",
  "software": {"name": "cognis", "version": "2026.12.4"},
  "federation_api_versions": [1],
  "a2a_protocol_versions": ["1.0"],
  "keys": [
    {"kty": "EC", "crv": "P-256", "x": "…", "y": "…", "kid": "f1-…", "use": "sig", "alg": "ES256"}
  ],
  "endpoints": {"federation": "/federation/v1", "a2a": "/a2a/v1"}
}
```

Served with `Cache-Control: private, max-age=3600` and an `ETag`.
`private` keeps proxies and CDNs from storing it: the receiver counts the
hour from its own fetch, so a copy from a shared cache would be older than
key rotation allows for (section 6.2). Returns 404 when federation is not
active.

`GET /.well-known/webfinger` is the other route without a proven caller
(section 4.4). `POST /federation/v1/login/token` takes the proof of the
caller in the body instead of the header (section 16.2).

Compatibility: an instance supports the current and the previous
federation API version. When two instances share no version, the
recipient shows "this instance needs an update" instead of the item.
There is no other negotiation.

### 6.2 Keys

- A dedicated ES256 key set, separate from the user-auth JWT key, which
  has no rotation and a different audience.
- Generated at startup with an atomic file write, like the JWT and VAPID
  keys (`ensure_jwt_keypair` in `cognis/bootstrap.py`), unless
  `COGNIS_REQUIRE_EXTERNAL_CRYPTO` is set. In that case (including HA)
  the key set comes from deployment secrets, and federation stays
  unavailable until it is provided. Startup never fails because the key
  is missing.
- The key set holds one or more keys and an `active_kid` used for
  signing. Discovery publishes all of them. New keys go to the end of
  the list.
- Receivers trust keys fetched over HTTPS from the sender's origin, as
  Mastodon and Matrix do, and cache them for up to one hour.
- Each controller measures the age of a document that it fetched itself
  with its monotonic clock, so a corrected wall clock makes no document
  last longer. The copy in the database has a date, and one in the future
  is not used. A usable copy that reached the database after a controller
  fetched its own document replaces that one, whatever the dates say.

**Rotation.** `rotate_key` (section 5.3) replaces a generated key in three
steps, so that every signed request is accepted by every receiver that
follows the rules above and in section 6.3:

| Step | When | Why then |
|---|---|---|
| Publish: add the new key; the old one signs | At once | |
| Switch: `active_kid` becomes the new key | 66 minutes later | A receiver may use a copy from just before the first step for 60 minutes. Its controllers share the copy, and their clocks may add 1 minute |
| Retire: remove the old key | 6.5 minutes after that | A request signed just before the second step is accepted for 60 s plus 30 s of skew (section 6.3) |

Both waits include 5 minutes for what does not happen at one moment on
the signing side: controllers whose clocks differ, and a network file
system that shows a new file late. Anything else that is signed with this
key later (section 16.2) must expire within the second wait, or lengthen
it.

- The leased loop `federation-key-rotation` looks every minute for a step
  that is due. It never takes two steps at once. After an outage of any
  length it goes on where the rotation stood.
- The key file is the only state: the keys, `active_kid`, and a record of
  the rotation (`old_kid`, `new_kid`, and `step_at`, from which the wait
  counts). Each step replaces the file atomically, so a crash leaves the
  state before or after a step. `step_at` is taken once a step is written,
  and follows in a second write, so neither a slow write nor a crash can
  make a wait too short. A record without it gets it from the next pass.
  Without a rotation there is no record, and only then can a release
  without rotation read the file. When the keys are changed by hand, the
  record no longer fits and the rotation ends; the keys stay usable.
- Controllers that share the file take turns through a lock on a file next
  to it and decide each step from what the key file holds under that lock.
  Every controller reads the key file whenever it signs a request or
  answers discovery, so it follows the steps of the others, and a file
  that the operator replaced, without a restart. A file that disappears or
  breaks while a controller runs changes nothing until its next start.
- Two controllers share a generated key file only in simple mode: during a
  rolling update of the single replica (the Helm Deployment starts the new
  pod before it stops the old one, on the same volume), or when an
  operator runs several controllers on one data directory. HA mode does
  not start without external crypto, so Cognis never writes the file
  there.
- The waits use the clock of the host. If it was ahead at a step and is
  corrected afterwards, the wait starts again. If it was more than 5
  minutes behind at a step and is corrected during the wait, the wait is
  too short by the difference. That is accepted: with such a clock the
  others refused every request already (section 6.3).
- A second `rotate_key` during a rotation changes nothing and says so.
  Rotation never creates a first key.
- A key from deployment secrets (`COGNIS_REQUIRE_EXTERNAL_CRYPTO`) and a
  file that this controller could not have created (a link, another
  owner, a read-only directory) are never changed. `rotate_key` refuses
  with the manual steps, and `status` tells from the order of the keys and
  `active_kid` which step comes next. The file does not show when each
  controller got it, so there is no time.
- Replacing a leaked key is not a rotation: the old key must go at once,
  and requests fail until the others have fetched the new one. The
  operator guide describes it.

### 6.3 Request tokens

Every federation and A2A request between Cognis instances carries
`Authorization: Bearer <JWT>`:

| Claim | Value |
|---|---|
| header `typ` | `cognis-federation+jwt`, required. Other tokens signed with the same key (section 16.2) use another type, so neither can stand in for the other |
| header `alg`, `kid` | `ES256`, a key of the sender |
| `iss` | Sender origin |
| `aud` | Receiver origin |
| `sub` | Acting principal: `@username@host` on the sender instance, or `instance` |
| `iat`, `exp` | `exp - iat <= 60` s |
| `jti` | Random; for logs and a later replay store (section 16.1) |
| `htm` | HTTP method |
| `htu` | Raw path plus query, exactly as sent. A target ending in a lone `?` cannot be signed, because servers do not report it |
| `bsh` | Base64url SHA-256 of the body (empty body: hash of the empty string) |

`sub = instance` is accepted only by the events, profile, and directory
endpoints. It never matches a grant.

The receiver, in this order:

1. caps the body size before reading it (per endpoint);
2. parses the token header and claims without trusting them;
   canonicalizes `iss`; refuses it if federation is not active toward
   that instance (mode, trust, block);
3. resolves `kid` **only among the keys of `iss`**, never through a
   global key lookup. When the keys are not cached, or `kid` is unknown,
   it fetches discovery from `iss`, subject to: at most one fetch per
   minute per origin, a negative cache of 10 minutes for origins whose
   discovery failed, a per-client-IP budget for fetches caused by
   unverified tokens, and a global concurrency cap. These limits are per
   process. No `federation_instances` row is created before a signature
   verifies;
4. verifies the signature, `aud == own origin`, and `iat`/`exp` with
   ±30 s skew and the 60 s lifetime cap;
5. compares `htm`, `htu` (from the raw request path, not the decoded
   path), and `bsh`;
6. requires `sub` to be `instance` (where allowed) or a handle whose host
   equals the `iss` host;
7. resolves `sub` to a federated principal `(instance_id, username)`.

Every failure in steps 1–6 returns the same 401 body. After verification,
authorization failures return 404 for resources the principal may not
know about.

Phase 1 has no replay store: tokens are audience-bound, short-lived, and
bound to method, target, and body, and every endpoint is idempotent or
monotonic (section 6.5). A2A `SendMessage` is the one call that creates
work; it is deduplicated by the A2A `messageId` (section 11.3).

### 6.4 Outbound transport

One HTTP client owns every call to another instance (discovery, profiles,
events, resources, A2A):

- `httpx.AsyncClient` with `trust_env=False`, `follow_redirects=False`,
  TLS verification always on, connect and read timeouts, and response
  byte caps checked against `Content-Length` and while streaming.
- A server has room for 16 KiB of what is no content: responses that
  announce another one (`100`, `103`), status line and headers, sizes and
  extensions of chunks, and trailers. Each byte of content makes room for
  16 others again, up to those 16 KiB. TLS has room of its own: 64 KiB for
  the handshake, and as much for what it keeps while it reads an answer,
  such as session tickets, new keys, a repeated handshake, and records
  without content. An answer with more fails like any other that is not
  acceptable. The bytes are counted on the connection, because the
  libraries for HTTP and TLS drop most of this without a word.
- All connections to other servers share one budget of 8,000 steps in a
  second. Answers are read on the event loop, and what that costs depends
  on the number of steps and hardly on their size. Steps are: a packet
  (3), something that comes out of TLS (1), 16 bytes that TLS or HTTP keep,
  and a small piece, whether it comes out of TLS or is content (up to 1,
  and nothing from 1 KiB on). After 100 steps a connection waits until the
  ones that asked before it had theirs, and until its share of time has
  passed, which is half of the budget. So a server that sends very many
  small pieces is read later, and holds up each other one by 100 steps
  (12 ms) at a time. All of them together leave about two thirds of the
  event loop to everybody else, and 60 % when they send nothing but new
  keys. An ordinary answer takes fewer than 100 steps and never waits. A
  long stream of small events gets an equal share while others attack. With
  30 attackers it takes about four times as long, until they stop.
- Each host has its own connections and places. A request that is cancelled
  at an unlucky moment leaves a connection that stays busy for ever. The
  host then gets new connections, and the old ones close after their last
  request, so an instance that was slow for a while can be reached again.
- These rules have one owner, `cognis/core/pinned_transport.py`. They hold
  for every server that this client or the OAuth client of MCP calls.
- TLS without DHE, where a server chooses the group: one of 10,000 bits
  keeps the event loop waiting for seconds.
- A destination check on every connection: resolve the host; unwrap
  IPv4-mapped, NAT64 (`64:ff9b::/96`), and 6to4 addresses; refuse any
  address that is not public (private, CGNAT, link-local, loopback,
  multicast, reserved, unique-local, cloud metadata). Explicit network
  lists back `ipaddress.is_global`, whose answers vary by Python patch
  release and include addresses no instance can have; then connect to the
  checked IP while keeping SNI and `Host`. This generalizes
  `OAuthDestinationTransport` from `cognis/core/mcp_oauth_network.py` into
  one shared transport with a bounded connection-pool cache.
- `COGNIS_FEDERATION_PRIVATE_DESTINATIONS` (infrastructure environment
  variable, comma-separated `host=CIDR` entries) allows named instances
  on private networks, for LAN deployments and tests. Link-local and
  metadata addresses stay refused. `COGNIS_FEDERATION_CA_FILE` adds a
  PEM bundle of private certificate authorities to the public ones for
  these calls only.
- Requests go only to the instance origin plus a fixed path, and to the
  domain of a short handle plus the WebFinger path (section 4.4). URLs
  inside remote payloads (avatars, media, links pointing elsewhere) are
  never fetched.
- Agents and programs outside Cognis use the same client: the address of a
  card that a person entered, the endpoint and the files at the origin of
  that card, a token endpoint that the person confirmed (section 11.5), and
  an address at the registered origin of an access key (section 11.6).
  These requests are not signed.
- A failure says whether the request can have arrived. Nothing was sent
  when no connection was made.
- Errors toward callers are uniform (`federation_unreachable`), so the
  lookup tools cannot be used to scan ports.

### 6.5 Events, versions, and the outbox

Instances notify each other with signed, content-free events:

`POST /federation/v1/events` with
`{event_id, kind, resource_type, resource_id, recipient, version}`.

- `kind`: `resource.updated`, `profile.updated`, or `resource.activity`.
  The last one says that something passing happens, such as an agent at
  work. It names the version from before, is never stored or repeated by
  either side, and gets the same 202.
- `resource_type`: `grant` (documents, agents, projects), `channel`, or
  `a2a_task`; for `profile.updated` it is `profile`, with the username as
  `resource_id`.
- `recipient`: the username on the receiving instance the event is for,
  or null for `profile.updated`.
- `version`: the resource's version on the sending instance.

Version sources:

| Resource | Version |
|---|---|
| Grant | `federation_grants.version`, bumped by every change, including revoke |
| Channel | New `federation_version` counter on the managed channel binding, bumped in every transaction that changes something the recipient can see |
| A2A task | `a2a_tasks.version` |
| Profile | `profile_version` on the user |

Every resource has a metadata endpoint that its principal can read even
after a revoke or decline, as long as federation is active between the
two instances:

`GET /federation/v1/resources/{resource_type}/{resource_id}` →
`{status, version, kind, title, owner_handle, owner_name, capabilities}`,
for an active share of an agent `agent_id`, its ID in the paths of the A2A
API (section 11.4), and for a channel `last_message_at`, which tells a new
message from other changes.

Once access ended, `title` and `owner_name` are empty: what the resource
or its owner is called by then is no longer the recipient's to know, and
the recipient keeps the title it has. An active resource that cannot be
used at the moment, for example because its owner is disabled, answers
404 like an unknown one, because its access may come back.

This is the only way a recipient learns that a resource is `revoked` or
`ended`. A refused request (federation off, instance blocked) means
"unavailable", not revoked, so re-enabling restores access. A 404 is the
answer both of an instance whose federation is off and of one that does
not know the resource. The reader cannot tell them apart, treats both as
unavailable, and repeats the read under its normal backoff and expiry.

Receiver rules:

- An event for an unknown resource whose metadata is already terminal
  creates nothing.
- On an event, the receiver re-reads the resource metadata as
  `recipient` and applies it only when its version is newer than the
  stored one. Terminal states (`revoked`, `declined`, `ended`) never
  move back; sharing again after a revoke creates a new grant. A
  duplicate or replayed event therefore changes nothing, without an
  event-ID store.
- The endpoint validates the event, writes it to `federation_inbound_sync`
  (one row per instance and resource, keeping the newest version) and
  answers 202. It does not look at the recipient, so the answer and its
  timing are the same for people who exist and people who do not. A
  leased worker then does the re-read, with the sender's backoff rules,
  and keeps the answer in the row. It does the same for every recipient,
  because the sender sees when its resources are read. A second job
  applies kept answers. It alone looks at the recipient and sends
  nothing, so neither its duration nor its errors reach the sender.
  To the endpoint, a row with a kept answer counts as gone: it takes no
  room, and a repeated event causes another read, as it does for people
  who do not exist. Beyond 1,000 kept answers, further ones are dropped.
  At most 1,000 rows per instance wait to be read; beyond that the
  instance gets 429.
- The second job drops events for an unknown, disabled, or blocking
  recipient (section 8.4).
- A controller that was overtaken, because another one handled a newer
  state meanwhile, creates nothing from the older one.

Sender rules:

- Events are written to `federation_outbox` in the same database
  transaction as the change that causes them.
- One leased worker (`DatabaseLeaseStore`) delivers them. A post-commit
  cluster signal wakes it; a periodic pass covers lost signals. It sends
  in parallel across instances, with at most one request in flight per
  instance, and marks a row delivered by compare-and-set so a row
  superseded in the meantime is not lost.
- Delivery is ordered per `(instance, resource)`: a newer event for the
  same resource replaces older undelivered ones.
- Backoff is per instance (1 minute doubling to 6 hours), so a dead
  instance does not stall the others. Undelivered events expire after
  14 days of failed delivery; time during which delivery is paused
  (section 5.1) does not count.
- The lease does not fence a request already in flight, so a duplicate
  delivery can happen; the monotonic receiver makes it harmless.
- Correctness never depends on delivery: the owning instance checks
  every access live (section 7), and the recipient re-reads when the
  person opens an item.

### 6.6 Rate limits

- Before verification: per client IP. After verification: per sender
  instance and per principal. Never per unverified `iss`.
- Settings: `federation.inbound_requests_per_minute` (per instance,
  default 600) and `federation.principal_requests_per_minute` (default
  120).
- A request with an access key counts per client IP, then per key with
  `federation.principal_requests_per_minute`. Wrong keys have limits of
  their own (section 11.6).
- The exchange of a sign-in code (section 16.2) has the same limits, but
  counts apart from everything else. Strangers on the sign-in page of an
  instance can cause it, and must not use up what its people need.
- `RequestRateLimiter` is per process, so the effective limit is the
  setting times the replica count. That is accepted and documented.
  Limits that protect inference (section 11.3) are enforced in the
  database.

### 6.7 Work that others cause

Another instance, an external agent, and a program with an access key decide
how large something is, what shape it has, and in how many pieces it
arrives. So for everything that is read from them:

- **It costs work in proportion to its size.** Nothing is searched, joined
  or cleaned again for every piece that arrives.
- **Only small things are read on the event loop**: up to 10,000 values of
  JSON. The content of documents, chats, answers, cards, listings and
  messages is parsed and cleaned in threads
  (`cognis/core/federation/foreign_work.py`).
- **Nobody gets all threads.** On one replica all of this work shares 4
  threads, of which one person has at most 2, and one instance, agent or
  access key has 1. A thread counts until it is done, also when nobody waits
  for it any more.
- **What no honest peer sends is refused before it is parsed**, because the
  parser of JSON, one search in a text and one validation keep every thread
  waiting until they are done.

| Limit | Number | Why this number |
|---|---|---|
| What a server sends besides content (section 6.4) | 16 KiB | As much as clients on Node.js take for headers. A chunk with one byte needs 5 to 12 others |
| What TLS keeps for itself (section 6.4) | 64 KiB | A long chain of certificates has 20 KiB |
| Steps for reading from all servers together (section 6.4) | 8,000 in a second, 4,000 for one connection | They take less than a third of a processor. An agent that writes 300 words in a second needs about 2,000, and a file still comes with 300 Mbit/s |
| Values in JSON with content | 200,000 | Parsed in some hundredths of a second. The widest table that a query for a document returns has 20,000 rows |
| Values in a message from a person or program | 20,000 | Text, 10 files, 20 answers, and some metadata |
| Escaped characters in JSON | 1,000,000 | More than 4 MB of another script have, with every letter escaped |
| Text of an answer | 700 × 1024 characters | What one event of a session holds. The rest is cut, and marked |
| Text of a document that is shown | 1 MiB | Some hundred pages. A longer one is offered as a download |
| Lines of one event of a stream | 10,000 | JSON is one line, or some thousand when it is written to be read |
| Events of a stream | 2,000 in a second | A model writes some hundred. Whoever sends more is read later, not refused |
| Time for reading one stream of an answer | a tenth of a processor, after 2 seconds | The same as for showing it (section 11.4) |

Reading the largest file that a message can have (10 MB) is the longest
single step: its base64 is decoded at once. A full garbage collection of the
process can take longer. It goes through everything that the controller
holds, so its length does not depend on what was sent, but whoever sends a
lot of small values causes more of them.

With TLS 1.3 and an OpenSSL before 3.5 a server can still ask for the group
`ffdhe8192`, which takes up to 0.2 seconds; Python 3.12 cannot turn that off.
The container image has a newer one.

## 7. Authorization on the owning instance

### 7.1 Federated principals

`federated_principals` caches the remote people this instance knows:
`principal_id`, `instance_id`, `username`, `display_name`, `bio`,
`avatar_image_id` (a local re-encoded copy), `profile_version`,
`fetched_at`, `short_handle` with `short_handle_checked_at` (section 4.4).
The cache can be rebuilt from the remote instance and never grants
anything by itself.

A federated principal is **not** a `users` row and never authenticates
to local APIs. Local predicates (`human_content_clause`,
`check_agent_access`, `resolve_project_role`, `skill_visibility_clause`,
`DocumentUserGrant` checks) do not change and never match a federated
principal.

### 7.2 Federated grants

One table and one predicate own all remote authority.

`federation_grants`: `grant_id`, `owner_email` (null once the account is
deleted), `owner_username` (kept, so an ended grant still names its
owner), `resource_type`
(`document`, `agent`, `project`), `resource_id` (lineage ID, agent ID, or
project ID), `document_kind` (`deliverable` or `artifact`, for
documents), `principal_id`, `capabilities` (JSON: `comment`, `act`;
a project grant has a role instead, section 12), `origin` (`share`,
`channel_send`, `project`), `version`, `status` (`active`, `declined`,
`revoked`), `created_at`, `updated_at`.

`cognis/core/federation/access.py` owns the predicate. It runs on every
federation request and checks, in this order:

1. federation is active toward the principal's instance (section 5.1);
2. the grant is active and belongs to the request's principal;
3. the owner is an active local user;
4. the resource is still eligible, under the existing local rules:
   - documents: the same checks as `set_person`
     (`cognis/core/document_people.py`): an owned document, not a
     personal app document, the managed-channel output fence, a live
     lineage head with the same owner, not expired or in Trash;
   - agents: the owner still owns the agent and it is enabled;
   - projects: the project is active and still owned by the owner;
5. the requested operation is within `capabilities`.

Only the resource owner creates grants (for projects, the project
owner). Documents lock the owned document and compare-and-set the grant
version, as `set_person` does; agents and projects use
`lock_resource_share_transition`. User deletion, document deletion or
Trash, agent deletion, and project archival revoke the related grants in
the same transaction and write `resource.updated` outbox events. A
checker and reconciler in `cognis.core.invariants` find grants whose
resource no longer exists.

The recipient declines on the owning instance:
`POST /federation/v1/grants/{grant_id}/decline` sets `declined`, bumps
the version, and shows the owner that the share was declined. Repeating
it changes nothing.

One grant service owns the table for every resource type: create, change
capabilities, revoke, decline, the metadata answer of section 6.5, and
the predicate above. Each resource type registers only its eligibility
rule and title.

### 7.3 Actor identity

`Actor` (`cognis/core/feedback/primitives.py`) gains
`federated_principal_id`, a third actor kind next to users and link
guests. Its identity is `federated:<principal_id>`, labeled with the
handle. `FeedbackSources.authorize` delegates to
`federation/access.py` for federated actors, and the Rich action
admission (`lock_act_authority` in `cognis/core/rich_actions.py`) locks
the grant row the way it locks a guest's share row. Action runs carry
`surface="federated"`. Comments, action runs, and audit rows record the
actor.

A federated actor has what a local person with the same grant has. Two
predicates of `Actor` say where the boundary makes a difference; no code
tests `actor.share_id` for it:

- `is_external` is true for link guests and federated actors. They read
  under the document owner's authority, and never see deliveries,
  submissions, email addresses, or whose runs there are;
- `is_guest` is true only for link guests. They have their own threads
  (audience `public:<share_id>`) and smaller limits. A federated person is
  proven by their instance, so they take part in the `internal` threads
  like people here, and have the limits of a signed-in person;
- `action_identity`, `file_binding`, and the document chat's reader key
  use `federated:<principal_id>`, so two principals never share an action
  run or a chat.

## 8. The recipient's instance

### 8.1 Inbound items

`federation_inbound_items` on the recipient's instance lists everything
shared with, or started toward, a local person from elsewhere:
`item_id`, `recipient_email` (FK users), `instance_id`, `kind`
(`document`, `channel`, `agent`, `project`), `resource_type`,
`remote_id`, `remote_agent_id` (agents), `title`, `owner_principal_id`,
`capabilities`, `version`, `status` (`pending`, `accepted`, `declined`, `revoked`, `ended`),
`answered_at`, `place_until`, `local_conversation_id` (channels and
remote agent chats), `created_at`, `updated_at`.

`answered_at` is the moment the recipient first opened, accepted, or
declined the item. Until then nothing may tell the other instance that
this person exists, so `profile.updated` goes only to instances whose
item has it, and an item that arrived `accepted` from a trusted instance
starts without it.

`place_until` is set when the owner withdraws a pending item without
`answered_at`: 24 hours after the item arrived. Until then it counts
toward the caps of section 8.3.

It holds metadata only. Content is read from the owning instance on
every open; the recipient side keeps no content cache.

Receiving an item writes to the local database and nothing else. The
resource metadata (section 6.5) therefore includes `owner_name`, the
owner's display name. A request that only existing people cause would
tell the sender who exists here: the owner's profile and avatar are
fetched only once the recipient accepts or opens the item, and an
arriving item does not make a profile that is known from before count as
used for the daily refresh (section 13). Reading and storing are separate
jobs (section 6.5), so a local error while an item is stored causes no
second read.

### 8.2 Presentation

- An inbox notification (`InboxNotificationRow`, kinds
  `federation.share.received`, `federation.channel.received`,
  `federation.share.revoked`, and `federation.share.declined` for the
  owner). Remote text is escaped, length-capped,
  and labeled with the origin ("via a.example").
- A "From other instances" section in Shared with me (Library). Remote
  channels and remote agent chats appear in the normal chat list,
  marked with the instance.
- Avatars and display names come from `federated_principals`.
- The local role still applies: a `viewer` cannot reply, comment, run
  actions, or message remote agents.

### 8.3 Acceptance

- From an instance in `federation.trusted_instances`, or from any allowed
  instance in `allowlist` mode: items arrive `accepted`.
- From any other instance: items arrive `pending`. The recipient
  accepts, declines (section 7.2), or declines and blocks the person or
  the instance.
- Caps: at most 20 pending items per recipient per instance and 100 per
  recipient overall. An item that its owner withdrew before the recipient
  answered it keeps its place for 24 hours after it arrived. Otherwise an
  instance could send any number of notices by withdrawing a share and
  sending the next one. Items over a cap are dropped silently with the
  same 202 response, and the drop count shows in admin status.
- `federation_user_blocks` (`user_email` plus `principal_id` or
  `instance_id`) lets a person block remote people or instances for
  themselves. Blocks live only on the recipient's instance. A block
  declines the pending and accepted items it covers, so the sender sees
  ordinary declines; removing the block does not bring them back.
- Trusting an instance later does not accept items that already wait.
- Declining takes effect locally at once. The notice to the owning
  instance is sent immediately and, until it succeeds, repeated by the
  periodic federation pass for up to 14 days.

### 8.4 Unknown recipients

Events addressed to a username that does not exist, is disabled, has
blocked the sender, or is over a pending cap get the same 202 response
as a successful delivery, so they cannot be used to probe for accounts.

### 8.5 Agent tools

Everything a person does here, their own agent can do through tools,
under the normal Intaris evaluation and only for the acting user:

- the person's own profile (section 4.3): read and change, with the short
  handle, the check of its domain, and the choice to be listed;
- incoming items: list, read the metadata, accept, decline;
- personal blocks: list, add, remove;
- external agents (section 11.5): list, preview, add, rename, refresh,
  remove. An agent cannot agree to what a changed card asks for.

These are not instance-management tools and need no admin. An instance
without a federation key does not offer `incoming_shares`,
`federation_blocks` and `external_agents`, because they are of use only while
federation can be active. The person's own profile is.

## 9. Federated managed channels

Use case: "Start a managed chat with @karel@k.example and help him pick a
present for me."

This reuses the native app channel (`cognis/channels/app_contact.py`,
`cognis/channels/managed.py`) with a remote recipient. The conversation,
turns, Intaris session, memory, tools, and inference stay on the owning
instance A under the sender, exactly as for app contacts. The external
managed policy (`cognis/core/external_managed_policy.py`) applies as for
any channel: the turn runs as the sender, so the agent has its identity
and the sender's core memories, which is what lets it help Karel pick a
present the sender will like. Ambient recall and memory writes are off;
the sender can grant memory search to the channel at creation, as today.

### 9.1 Publication on A

- **Channel type.** Bindings, deliveries, and observed targets of a remote
  person use channel type `federated`, on the agent's existing app channel
  account (`app_channel_id(owner, agent)`), whose own type stays `web`
  (`account_channel_type`). One predicate, `app_like_channel(channel_type)`
  in `cognis/channels/constants.py`, replaces the checks that treated
  `"web"` as the only app channel. Like app topics, `federated` bindings are
  not route-exclusive.
- **Target.** `search_channel_targets` returns a remote person from the
  people search (section 13), with a `target_ref` whose
  `chat_id = sender_id =` the canonical handle. Handles start with `@`, so
  they cannot collide with email-keyed `web` targets.
  `agent_conversation_create_channel` accepts that `target_ref`. It refuses
  while federation is not active toward the instance, and records the
  observed target (`observe_federated_recipient`) then and not at search,
  so that a search leaves nothing behind. `send_channel_message` does not
  reach remote people: a single message has no chat that they could accept,
  answer, or end. The developer instruction of the chat names the person
  only by handle, because the display name is their own text.
- **Delivery.** `AppContactService.deliver` publishes the message into the
  app delivery projection on A. `app_channel_deliveries` has a nullable
  `recipient_principal_id`; `recipient_email` is nullable, and exactly one of
  the two is set. Publication is one transaction: the projection, read
  access to the documents in the message (see below for a new chat), the new
  `federation_version`, and the outbox event. So a retry finds all of it or nothing, and a refusal or
  an end that came first leaves nothing on K. Lock order: account, binding,
  documents, instance, person. The username is fixed there (section 4.1).
  Nothing that local delivery does for a recipient account happens: no
  contact conversation on A, no recipient sidebar, no local grant.
- **What "sent" means.** A delivery counts as sent once it is published on
  A. Whether K knows is a separate fact: A stores the newest version that K
  read the metadata of (`federation_notified_version`), and
  `agent_conversation_get` reports `recipient.access` (`nothing_sent`,
  `readable`, `ended`) and `recipient.instance_notified`. Nothing says that
  the person read or accepted it. The managed binding state machine does not
  change.
- **Shared documents.** A deliverable or document sent in a message
  creates a read-only `federation_grants` row (`origin="channel_send"`)
  in the publication transaction once K knows the chat, the federated
  counterpart of `grant_person_on_send`. If the owner's last word about a document and this
  person was to stop sharing it, the whole message is refused, as for people
  here. The recipient opens documents through section 10.
- **Other transitions.** Every transaction that changes what the recipient
  sees calls `record_channel_change` (`cognis/core/federation/channels.py`)
  under the binding's row lock. It bumps `federation_version`, writes the
  outbox event, and records in `federation_ended_at` when the person lost
  access. Before the first message is published it announces nothing.
- **Activity.** The in-memory `schedule_change` signals for `working` and
  `queued` stay best effort: they send a `resource.activity` event (section
  6.5) without the outbox and without a new version, at most every two
  seconds for a chat.
- **Periodic pass.** Under the lease of the sharing maintenance,
  `RemoteChannels.maintain` records the end of chats whose time ran out and
  announces the current version again when `federation_notified_version` lags
  and no event waits.
- **Chats that nobody heard of.** Until K read the metadata of the chat for
  the first time, a message shares no document: publication only checks that
  the owner did not stop sharing one. The transaction that answers this first
  read as live creates the grants for all messages until then. So a chat that
  ended before leaves neither itself nor a document on K, and nothing has to
  be taken back.
- **Ends.** A chat that the agent completed takes no replies and stays
  readable until its own expiry (at most 30 days), because its last message
  is published together with the completion and K keeps no copy. The person
  ends that reading by removing the chat or blocking the sender, the owner by
  closing the chat. Every other end stops reading at once: end, expiry,
  failure, cancellation, a block, `allowlist`, `off`, a disabled or deleted
  owner. The owner can also close a chat while a message waits, which other
  channels refuse: publication is one transaction, so nothing is half sent,
  and a message that still waits finds the chat closed.
- **Inbound replies.** A reply from K is admitted like an app contact
  reply (`platform_data.app_binding_id`), with a check of the handle and of
  the chat's state instead of the `User` and `AppContactBlockRow` checks.
  It is always held first and admitted by the drain, whose admission commits
  together with the turn. So a crash in between neither loses a confirmed
  reply nor starts a second turn when K repeats it. Once the agent has
  completed the chat, A refuses replies, also while the last message is
  still being published. The sender of the message is untrusted input.

### 9.2 Federation API for the recipient

Under `/federation/v1/channels/{binding_id}`, authorized by "the request
principal's handle equals `binding.chat_id`". Every refusal that depends on
who asks, or on a chat that was never announced or has ended, is the 404 of a
chat that does not exist.

| Route | Owner method |
|---|---|
| `GET /` | `AppContactService.view` plus activity |
| `POST /replies` | `reply` |
| `POST /end` | `end_remotely`; also where K delivers a decline |
| `DELETE /queued/{message_id}` | `withdraw_queued` |
| `GET /messages/{delivery_id}/attachments/{artifact_id}` | `RemoteChannels.attachment` |
| `GET /avatar` | the agent's picture, as WebP |

The view uses a federation DTO (`cognis/core/federation/channel_api.py`),
not `AppContactView`:

- no sender: K knows the owner from the metadata (section 6.5), and the
  email never leaves A;
- the agent's name and a hash that changes with its picture;
- messages, newest 1,000 or 4 MiB of text, with `shortened` when older ones
  were left out; attachments with a type and size, and documents with the ID
  of the grant that opens them (null once it ended);
- queued replies, which the person can delete;
- `status` (`active`, `completed`), `can_reply`, `working`, `expires_at`,
  and the version;
- the content-free activity projection, reduced to status and timing and to
  the names of tools that every Cognis has. Any other tool is called `tool`,
  because its name can say what the owner has connected. No call, turn, or
  sort IDs.

A reply carries the person's `client_message_id`. Repeating it returns the
same success and creates no second message or turn, also after the chat took
its last reply.

### 9.3 Recipient side on K

- An event for an unknown binding creates an inbound item of kind `channel`.
  With the acceptance (section 8.3), or at once for a trusted instance, the
  item gets a local contact conversation (`context_type="web"`,
  `title_source="app_contact"`, `context_data.federated_item_id`). It is only
  the chat's place in the person's chat list: it holds no messages, and no
  turn can run in it. Conversations need an agent, so these refer to the
  hidden system agent `system:remote_contact`, which never runs.
- **Invitation.** The invitation shows who, from which instance, and the
  title, as foreign plain text. The first message appears after accepting:
  reading it would mean asking A as the person, which tells A that they exist
  (section 8.4). For the same reason K does not ask A for the metadata of an
  invitation that somebody looks at, as it does for other items. Accepting
  lets K fetch the sender's profile (section 8.1), in the name of the
  instance. Only the first read names the person.
- K's existing recipient routes (`/api/v1/app-contacts/{contact_id}`)
  serve a remote contact, using K's `item_id` as `contact_id`: K checks
  the person's local role and item, calls A as the person, and maps the
  federation DTO to `AppContactViewResponse`. Two routes are only for remote
  contacts: `/messages/{message_id}/files/{file_id}` and `/avatar`. K stores
  no message.
- **Foreign content.** Messages, queued replies, names, and titles go
  through `ForeignText` (section 10.2). Files and pictures come through K,
  which decides their type from their bytes and sends them sandboxed, never
  as something that acts. The transcript is marked `data-foreign-instance`,
  so diagrams that load or link stay text and no link becomes a chip of K's
  own content. `AppContactChat.svelte` always shows the person and the
  instance.
- K turns events into the existing local
  `CONVERSATION_UPDATED`/`SIDEBAR_CHANGED` signals
  (`cognis/core/contact_changes.py`), and the UI re-reads
  on push, as it does today. Nothing polls. Metadata carries
  `last_message_at`, so that only a new message makes a chat unread.
- **End and remove.** Ending, removing the item, and deleting the chat from
  the list all decline the item: at once on K, and on A as soon as its
  outbox event (`POST /end`) arrives. "End and block" also stores the block
  (`federation_user_blocks`), which declines every other item of that
  person.

## 10. Federated documents and apps

Use case: share a document or a live app with `@karel@k.example`, with
comments and actions.

### 10.1 On the owning instance A

A `federation_grants` row of type `document` with capabilities `comment`
and/or `act`. The federation API mirrors the public feedback reader
routes (`public_router` in `cognis/api/routes/feedback.py`) for the
federated actor (section 7.3), with the grant mapped to its feedback
subject:

| Route under `/federation/v1/documents/{grant_id}` | Purpose |
|---|---|
| `GET /definition`, `GET /details`, `GET /data` | Rich definition, details, and live data of the lineage head |
| `GET /custom-sources/{id}`, `GET /custom-assets/{id}`, `GET /media/{id}`, `GET /map-tiles/{z}/{x}/{y}.png` | Assets the renderer needs |
| `GET /source`, `GET /source/bytes`, `GET /source/download`, `GET /sources/resolve`, `GET /sources/text` | Artifact content, exports, and comment anchors |
| `GET /revisions` | The revisions that the reader can open, with number, title, time, and the name of the author |
| `GET /events` | Event stream of an open document |
| `POST /actions/{name}/runs`, `GET /action-runs`, `GET /action-runs/{id}`, upload and result-file routes | Actions (`act`) |
| `GET`/`POST /action-runs/{id}/fix` | Asking the owner to fix an own failed run (`act`; asking also needs `comment`) |
| `GET`/`POST /threads`, `GET /threads/{id}`, `POST /threads/{id}/entries`, `PUT /entries/{id}`, `POST /threads/{id}/resolution`, `POST /threads/{id}/moderation` | Comments (`comment`). Only the author of a thread, or the owner here, resolves or removes it |
| `GET /chat`, `POST /chat/messages` | The reader's own document chat. Writing needs `act` |
| `GET`/`POST /audio`, `GET /audio/estimates`, `GET /audio/{job}`, `GET /audio/{job}/parts/{id}` | Listening to a revision |

Actions run exactly as for link guests today: `RichActions.run`
executes under the owner's authority and workflow, after
`FeedbackSources.authorize` admits the federated actor.

Details of the contract (`cognis/core/federation/document_api.py` has the
limits that both sides use):

- Every route takes `revision`, the ID of an older revision, and is about
  the current one without it. `FeedbackSources.shared_document` decides
  about it in each request, with the same grant as for the current one. The
  revision must belong to the document of the grant and to the owner who
  gave it, as a grant for a person on A opens only the revisions of its
  owner. Everything else answers 404. As for people on A, an older
  definition shows the data of today, a comment belongs to the revision on
  which it was made, and starting an action names the revision that the
  reader saw.
- `comment` and `act` also cover reading what they bring: threads need
  `comment`, action runs and their files need `act`. A missing capability
  answers 403, because the caller knows the document; everything else that
  the caller may not know answers 404.
- An answer with a file carries its length in `Cognis-File-Length`, next to
  `Content-Length`, which a proxy may drop. The reader refuses a file
  without it, and one that ends early never looks complete.
- A definition is served without inline workflows and chat instructions. An
  action is started by its name, so the workflow is replaced with a
  placeholder that satisfies the format. Quiz solutions are encoded, as for
  every other reader. `GET /sources/text` reads the same definition. Text
  that the page shows is unchanged, and so are its digests in comments.
- The agent of the document chat reads what its reader may read: this same
  definition, and private notes only for the people of the project. In a
  document with private notes it cannot read or change the data sources
  themselves for anybody elsewhere, also not for the project's people,
  because the stored notes name their authors by email.
- The owner's side is named by its public name (section 4.3) in threads,
  never by email, and without a picture.
- An action runs once per `idempotency_key`. After a lost answer the open
  document repeats the same request with the same key and uploads. The key
  is not kept when the page is closed, as for local readers; the run is
  then in the list of the person's runs.

**Event stream** (`cognis/core/federation/document_events.py`). While
somebody on K has a document open, K holds `GET /events`, a server-sent
event stream. An event says that something changed, never
what: the ID of the current revision, the current revision of every
source by lineage, whether action runs of the document have news, and
whether its discussions changed. Like people on A, a reader who may act
hears of a run whoever started it, and sees only their own runs; without
`act` they do not hear it, and without `comment` they do not hear of
discussions. The reader then asks for the content as before, and that
request is authorized again.

- The first event says what is current, so nothing is missed between two
  streams. The changes come from `DocumentWatches`, which people on A use.
  What was commented between two streams nobody knows, so with the first
  event of a new stream K lets open windows read the discussions again.
- After an event, changes of the next 3 seconds become one. Everybody who
  is told reads again, and one person may ask only so often (section 6.6).
- A asks the predicate of section 7.2 again before every part that it
  sends, and at least every 15 seconds. It looks for ended grants as soon
  as anything for another instance is committed on any replica. So a
  revoke, a decline, Trash, and deletion end the stream at once; a block,
  `off`, and a disabled owner within 15 seconds. No event leaves A after
  the stream ended, also none that waits for a slow connection. An event
  that waited when a block, `off`, or the disabling was committed can
  still leave within those 15 seconds; it names revisions and has no
  content. The same holds for news about action runs or discussions that
  waited when `act` or `comment` was taken away. The database query that
  asks for the access comes on top of the 15 seconds. What A already handed
  to the connection, and the answer to a request that it admitted before,
  can still arrive, as on one instance.
- News that a reader may not hear asks nothing about them. A keeps it, and
  says it when `act` or `comment` was given, within those 15 seconds.
- Per replica: 32 streams per person, 256 per instance, 1,024 altogether,
  one hour each, and one stream per grant (a new one ends the one before).
  Above that A answers 429. While a stream waits it holds no database
  session. A change replaces the one that a slow reader did not take, and
  a reader who takes nothing for 30 seconds is cut off.

**Document chat.** Whoever may run the actions of a document may use its
chat, as on one instance. The person has their own conversation on A. Its
turns run with the owner's agent under the document's hard step profile
and the existing policy (`cognis/core/document_chat_policy.py`), and read
and write no memory. A message is untrusted input, and a repeated
`client_message_id` starts one turn. The definition says only that there
is a chat; the state has the greeting, the suggestions, and the
transcript, whose items have derived IDs. IDs of the conversation, of its
sessions, and of its turns stay on A.

**Listening.** A recording is made on the owner's account, as for guests
with a comment link: at most one narration and three podcasts for a
revision, which everybody who came from outside shares. Recordings that
the owner made for themselves are not listed or served.

### 10.2 On the recipient's instance K

The document opens in K's normal document viewer. K's controller
fetches every resource from A as the recipient on each request; there is
no content cache, so a revoke takes effect on the next request, with one
exception that lasts a second. Requests
of one person for the same thing that begin within a second become one:
after an event all windows of a person ask together. The
answer is gone once they have it, and nobody joins a request that began
before a change. So a window can show something that A allowed up to a
second before it asked.

**Revisions.** The page shows the current revision and changes with it. An
older one is opened from the history or by its address
(`/library/shared/<item_id>?revision=<id>`), and also from a comment that
was made on it. It goes through the same requests, checks, and cleaning,
and ends with the share. A revision that the owner removed answers
`revision_not_found`, and the page offers the current one, for an open page
on return to it. A comment is stored for the revision on which it was begun,
also when the page has moved on meanwhile. Leaving the page with something
that was not sent asks first.

A cannot keep K or the browser asking: an answer about another revision than
the one that was asked for is refused, an answer alone leads to at most three
more reads of the live data and to 20 pages of discussions, and nothing else
is read again without the person or an event of the stream.

**Live updates** (`cognis/core/federation/shared_document_watches.py`).
The viewer watches a shared document over the WebSocket that it uses for
documents of K (`watch_shared_document`). All windows of one person on
one document share one stream from A, whichever replicas they are
connected to: the replica with the lease `shared-document:<item_id>`
listens, and tells the others with the content-free cluster signal
`shared_document_changed`. When it stops, another one takes over. K checks
the item, the policy, and the person's blocks before it passes an event
on, takes nothing from an event but IDs in their fixed format, and passes
on at most one in a second. Without a stream, because A refuses it or does
not answer, K tries again after 2 seconds to 5 minutes. Meanwhile the
document is read when it is opened, after an action, and when the person
returns to its window.

Rendering rules:

- K re-validates a remote Rich definition with its own Rich models
  before rendering it. Every asset reference is rewritten to K's proxy
  routes for this item, and every other URL that a browser would load by
  itself is removed, so opening a document never makes the recipient's
  browser contact A or a third party. Ordinary `https` links stay, as in
  any document; they open only when the person follows them, in a new
  window and without a referrer. Links into A's own UI are removed,
  because the recipient has no account there, and links into K's, because
  the recipient is signed in there. This holds for everything that the
  viewer makes a link of: Markdown links and their definitions, addresses
  in angle brackets, and bare ones. Only a full address with `//` is a
  link, because a browser reads `https:/settings` as a page of K. The host
  counts as a browser reads it, also in Unicode, with escapes or with the
  default port written out; an address whose host is not certain is no
  link. In text the words stay, and an invisible character breaks the link.
  An address on another port of A or K is another server, and stays.
- Proxied bytes are served through `private_artifact_response`
  (`sandbox; default-src 'none'`), with a filename and MIME type K
  derives itself. HTML artifacts use `HTML_ARTIFACT_CSP` in the
  sandboxed viewer. Proxied content is never served under
  `ARTIFACT_VIEWER_CSP`, which allows same-origin scripts.
- Custom blocks run only inside their existing sandboxed frames. That alone
  does not keep them from contacting somebody: in Chromium a script could
  navigate its own frame, so an outer frame forbids that, and WebKit opens
  `preconnect` connections under any content policy. A custom block of
  another instance therefore starts by itself only in Chromium. Elsewhere
  the person starts it once: `federation_inbound_items.custom_views_allowed`
  keeps the answer for this person and document, for all of its blocks and
  later revisions, on every device. What such code could do is to tell
  somebody that the document is open; its owner sees that from K's requests
  anyway.
- HTML files are shown without scripts.
- Remote HTML, SVG, and scripts therefore never run with K's origin.

An accepted document has a place in the person's own app like every other
one. It opens in a dashboard window and stays in the dock
(`shared:<item_id>`), is listed among the recent documents, can be starred
(`federation_inbound_items.starred`), and is found by its title in the
Library and in Spotlight. The recent documents and Spotlight look among
the 100 accepted documents that changed last. The star and the leave for custom views are
never sent to A.

### 10.3 The recipient's agents

An accepted inbound document item has a local content reference
`fed_<item_id>`. `artifact_read` and `artifact_get_content` resolve it by
fetching the source export from A as the recipient (the Markdown export
for deliverables, the bytes for artifacts), under the existing size caps
of those tools. The reference resolves only when the item is accepted
and the acting user is the recipient. The content is untrusted and
passes the normal tool-result trust boundary.

Accepted limit: an unshare stops future reads but cannot remove content
an agent has already read into its transcript, the same as with local
sharing.

### 10.4 Compared with sharing on one instance

Decision (27 Dec 2026): sharing across instances works like
sharing within one. A difference is allowed only where the boundary makes
it unavoidable, and the user guide names it. "Same" below means the same
as for a person on A with the same grant.

| What a person can do | On another instance | Why it differs |
|---|---|---|
| Read, filter, turn pages, see pictures and maps | Same | |
| See changes of the document, its data, and its discussions while it is open | Same. Changes that follow each other within 3 seconds come together. Without a stream: on open, after an action, on return to the window | Limits between instances |
| Run actions, undo, see the own runs and their files | Same. A file can have 20 MB | A request between instances is read whole before it is believed. On A only the intake input takes more (200 MB) |
| Ask for a fix of an own failed run | Same: a comment for the owner | |
| Comment, reply, edit, resolve and remove own threads, see all threads | Same page with the same **Reply**, with names and handles | No pictures of authors: they would be loaded from A |
| Take part in the document chat | Same | The transcript has no picture of the agent |
| Attach a file in a chat with a shared agent | The agent gets the text of the file. For a person on A it opens the file with a tool | The agent's tools do not reach files of other people (section 11.3) |
| See a document that a shared agent wrote | A link in the answer opens it. On A it is shown in the chat as well | It is read from A by its reference, like a shared document |
| Listen to a document | Same formats, with the standard voice | The recording is made on the owner's account and shared, because the person has none on A |
| Download, export as PDF, HTML, and Markdown | Same | |
| Use custom views | Same in Chromium. Safari and Firefox ask once per document | Only Chromium keeps the code from contacting others |
| Use an HTML file with scripts, and comment on places in it with a capture | Shown without scripts, comments are about the whole file | Its scripts could contact anybody |
| Play videos of other sites, follow links to other documents of A | Videos are links, links into A are removed | The browser contacts only K, and the person has no account on A |
| Open older revisions, comment on them, listen to and export them | Same | The history names authors, and no email address |
| Open the document in a window, pin it to the dock, star it, find it under recent documents | Same | |
| Find it in the Library and Spotlight | By title. It is listed under **Shared with me**, not between the own documents | K has no copy to search or sort by content |
| Phone layout | Same viewer | |
| Look at the details beside the document | Revision, format, size, data, actions, live status, and when it was shared. No access list, labels, project, or conversation. The history has the dates of the revisions | What is left out names people by email, leads to pages of A, or sorts A's Library |
| See private notes on items | Neither can. They are for the owner and the people in the document's project, also those on other instances (section 12.1) | |
| Get a notice that something was shared | Same, and it waits for **Accept** | Anybody who knows a handle can send something |
| Get a notice about a reply or mention | Neither has one | |
| Speak a comment | Neither can | |
| Let the own agent read it | Yes, by `fed_<item_id>`. On A a grant to a person does not reach their agents | |
| Let the own agent run its actions or comment | Neither can | |

What an owner took out of a document stays in its older revisions, for
people here and elsewhere alike. Trash keeps its rule for single revisions:
one that somebody has opened with its comments, here or elsewhere, counts as
in use and goes only with the whole document.

## 11. A2A

### 11.1 When A2A is used

A2A is used whenever the work runs on an agent of another instance and
the request starts on this side:

- our agent calls a remote agent (`agent_conversation_create`/`send`
  with a remote agent as target);
- a person chats with a remote agent from their own UI;
- a project agent calls a federated participant's agent;
- an agent outside Cognis takes the place of the remote agent
  (section 11.5), or a program outside Cognis that of the caller
  (section 11.6).

It is the remote counterpart of a managed conversation with an agent:
the caller sees messages, task status, and result artifacts, never the
remote agent's tools, transcript, or memory.

Cognis uses `SendMessage`, `SendStreamingMessage`, `GetTask`, `ListTasks`,
`SubscribeToTask`, and `CancelTask` of A2A 1.0. Between Cognis instances the
`resource.updated` event for an `a2a_task` replaces push notifications, which
only programs with an access key have (section 11.6). An agent can ask a structured question in the
middle of its work (`INPUT_REQUIRED`). A question at the end of an answer is
simply part of it, and the caller continues on the same `contextId`.

### 11.2 Server: exposing an agent

- The owner exposes an agent to a remote person with a
  `federation_grants` row of type `agent` (share dialog: "Share with
  @karel@k.example"). Phase 1 has no anonymous or public A2A access.
- Each exposed agent has a federation step profile
  (`agents.federation_step_profile_id`), a hard profile that bounds its
  tools in every A2A turn. The default is a new system profile
  `system:federation`: hard mode, and only the clock, `web_search`,
  `web_fetch`, `knowledgebase_search`, `knowledgebase_read_source_context` and
  `skill_load`, each named, because a tool group can grow. The knowledge base
  tools reach only the knowledge bases assigned to the agent: an A2A turn
  outside a project has an agent access context and no membership path, and
  `resolve_knowledgebase_access` requires the assignment, for search and by ID.
  Skills work the same way: an A2A turn outside a project
  (`WorkProject.agent_skills_only`, decided by the stored conversation) reads only
  the skills attached explicitly to the agent (`skills.items`, enabled). Skills
  attached to all agents, the owner's or Cognis's own, and every other skill the
  owner can read do not exist for it: not in the catalog, not for `skill_load` by
  ID or by name, not for `skill_search`. `skill_access.list_readable_skills_in_work_project`
  applies the rule, and `_handle_skill_load` applies it to a skill that the
  turn's plan pinned (`a2a_skill_limit`). An agent without attached skills keeps
  the tool and finds nothing. Inside a project section 12.3 applies. The owner may choose `system:federation` or another hard profile
  that a user created; `storable_profile` (`cognis/core/a2a_policy.py`) refuses
  every other system profile, such as `system:document-chat`, for the agent and
  for a key. Values stored before that rule stay readable and keep working.
  Where an administrator customized `system:federation`, the stored profile
  stays as it is and does not get the knowledge base tools or `skill_load`
  outside a project; the skill rule above applies to it all the same.
- Returning deliverables is a separate owner choice per agent
  (`agents.federation_returns_documents`).
  `write_deliverable` and `attach_artifact` are execution-contract tools
  that step profiles cannot grant or remove, so
  `channel_grant_admission` (`cognis/core/step_profiles.py`) treats
  `federation` boundaries like `channel` boundaries: the two tools exist
  in an A2A turn only when the owner allowed returned deliverables.
  Returned attachments must pass `artifact_authorized_for_conversation`
  for the A2A conversation and must have been made for the task: what the
  agent may read elsewhere is its owner's, and an earlier result belongs
  to its own task. A deliverable must come from one of the task's turns.
  Other files do not record a turn, so they must be written by the agent
  and not by a person (`message_role`), and be newer than every file that
  the conversation had when the task was admitted (`files_after`).
  When the clocks of two replicas differ, that can withhold a file, but it
  never returns one of another task. The output of a video job is never a
  result: no turn makes it, and it can finish during any later task. What a
  turn presents is stored when it ends. A controller that takes the turn over
  before queues the same revisions again from the results of the two tools. This
  is checked when the agent presents a file and again when the task is
  settled. `write_deliverable` takes only
  `content`, `format`, `title` and `outputs` here, because its other
  arguments reach other documents, actions, projects and public links.
- A2A turns run on the owner's executor, so tools within the federation
  profile use the owner's credentials by reference, under the agent's
  `allowed_credentials`, as for a local person using the agent on the
  owner's executor. Values never reach the model or the caller.
- `request_credential`, `list_credentials`, `request_auth_challenge`,
  orchestration, memory mutation, management, package, personal, tool
  discovery and todo tools are never exposed in A2A turns, whatever the
  profile admits (`cognis/core/a2a_policy.py`). The same check runs at
  exposure, at dispatch and for nested program calls.
- `request_user_input` asks the remote person. It exists only in the turns of
  a task whose caller said that it can answer (section 11.3).
- An Agent Card per agent at `/a2a/v1/agents/{agent_id}/agent-card.json`,
  served only to principals holding a grant (everyone else gets 404) and to
  programs with a key for the agent (section 11.6).
  Fields per A2A 1.0:
  - `name`, `description`, `version`;
  - `supportedInterfaces`: `HTTP+JSON` at `/a2a/v1/agents/{agent_id}`,
    `protocolVersion: "1.0"`;
  - `capabilities`: `streaming: true`, `pushNotifications: false` (`true`
    for a key with an origin), and the
    extensions for drafts and questions (section 11.3), neither of them
    required;
  - `defaultInputModes`, `defaultOutputModes`;
  - `skills`: one, with the agent's description, which is all that an
    owner says about what the agent can do;
  - `securitySchemes`: one HTTP bearer scheme (`bearerFormat: "JWT"`,
    described as the Cognis federation request token). For a program it is
    the same scheme without the format, described as the access key.
- The stubs `GET /.well-known/agent.json` and
  `GET /api/v1/agents/{id}/card` (both return 501) are removed.

### 11.3 Server: mapping A2A onto Cognis

**Conversation.** A `contextId` is bound to `(principal, agent)`. It maps
to one conversation owned by the agent owner, with the agent,
`context_type="a2a"`, and the principal recorded as external
participant. The first message without a `contextId` creates it.

**Policy.** `cognis/core/a2a_policy.py` applies these floors. A2A
conversations have their own check beside `external_managed_policy`,
because a channel's policy comes from an immutable creation snapshot and
turns recall off, while here the profile is resolved every turn and
recall works for the remote person:

- memory works as for a local person using a shared agent
  (`docs/specs/28-agent-sharing.md`, Mnemory `(user, owner)` keying),
  with the remote principal in the place of the grantee: the agent keeps
  its owner-authored identity and knowledge (assistant-role records with
  `user = owner`), and gets its own per-person memory with this remote
  person on this agent. Recall and remember work within that scope, so
  the agent remembers earlier conversations with the same person. The
  owner's personal memories are never included, and nothing the remote
  person says is written into the owner's or the agent's own records;
- the agent's federation profile, resolved every turn through
  `StepProfileRegistry.require_definition` as a hard boundary
  (`level="federation"`). A missing or no-longer-hard profile fails the
  turn closed and the task becomes `FAILED`;
- decision: the profile bounds which tools a remote person can use, and
  the executor bounds what those tools reach. The tools have no network
  rules of their own for A2A turns, because any other route of the agent,
  such as a shell, would reach the same addresses. Network protection is
  an isolated executor with a network policy, which the guide recommends
  for an agent that is shared with people on other instances. An executor
  rule for the audience `federated` (`02-agent-model.md`, "Conditional
  bindings") puts only this work there;
- message text is never parsed as a slash command;
- files in a message become attachments of the turn that belong to the
  owner. Their type comes from their content, and a name that claims
  another one gets the ending of that type, because viewers go by the
  name as well. Text files are added to the message as untrusted context,
  and an address of a file is refused;
- normal Intaris evaluation.

The owner can read these conversations; the caller cannot.

**Memory subject.** Today every Mnemory path takes its subject from the
turn's user (`MnemoryProvider._headers`, `_load_identity_payload`, the
memory tools, and the remember queue with its actor and drift checks in
`cognis/core/remember_queue.py`). A2A turns run as the owner, so Phase 1
introduces a turn-owned **memory subject**, separate from the acting
user:

- For `context_type="a2a"` it is derived from the conversation's
  recorded principal: `<principal_id>@federated.invalid` (a reserved
  domain that can never collide with a real email), with Mnemory owner
  (`aow`) = the agent owner. The turn entry point sets it once. Code
  that acts for a conversation outside a turn (context assembly, evidence
  markers, the remember queue) derives it from the conversation again.
  An A2A conversation without a usable principal is an error, never the
  owner.
- It is the only memory identity input to `MnemoryProvider._headers`,
  the identity and core-memory load, the memory tools, the remember-queue
  payload, the trusted-evidence actor, and the queue's drift checks.
- When unset it equals `session.user_email`, so no existing turn changes.
- Executor, credentials, secrets, Intaris, and usage stay with the
  owner.

Mnemory already treats the subject as an opaque string and accepts a
separate owner, so no Mnemory change is needed.

**Tasks.** `a2a_tasks` (metadata only): `task_id`, `context_id`,
`conversation_id`, `principal_id` or `access_key_id`, `agent_id`, `message_id`,
`message_hash`, `direct_turn_request_id`, `state`, `error_code`,
`cancel_requested_at`, `takes_questions`, `question_id`,
`final_event_ref`, `artifact_ids`, `files_after`, `version`,
`created_at`, `updated_at`. The row is written in the transaction that
admits the turn (`admission_transaction_participant` of `submit_turn`),
which also stores the message and checks the access and the limits. So
there is no task without a turn that some replica runs, also after a
crash, and no turn without a task. A request that dies before that
transaction accepted nothing, and its repetition starts the message. The
conversation has to exist earlier. Its ID is derived from the principal,
the `messageId` and the hash of the request, so repetitions use the same
one, and another text under the same `messageId` never reaches it. An
empty conversation can stay behind if nobody repeats the message.

| A2A | Cognis |
|---|---|
| `SendMessage` | First looks up `(a2a:<principal_id>, messageId)` and returns the existing task if there is one (409 if the payload differs). Only a new `messageId` is checked further: on a context whose task is not terminal it gets `context_busy`; otherwise it admits a turn through the turn scheduler as an inbound participant message, with `idempotency_scope = a2a:<principal_id>` and `idempotency_key = messageId` on `direct_turn_requests`. Returns the task in `SUBMITTED` (or `REJECTED`). With a `taskId` it answers the question of that task |
| `SendStreamingMessage` | The same admission, and the answer is the stream of the task |
| `SubscribeToTask` | A stream of an open task. `GET`, as the protocol says, and `POST`, as its SDK sends it. An ended task answers `UnsupportedOperation` |
| `TASK_STATE_SUBMITTED` | Admitted, not yet running |
| `TASK_STATE_WORKING` | Running. The status message says what kinds of tools work right now, in fixed words such as "web search". Any other tool is "a tool", because its name can say what the owner has connected. While the owner has to approve a tool, give a credential or sign in somewhere, it says only that the agent waits for its owner. The same is in the metadata of the message as `working_on` and `waits_for_owner` |
| `TASK_STATE_INPUT_REQUIRED` | The agent asks the person something and waits. In `a2a_tasks` this is `working` with a `question_id` |
| `TASK_STATE_COMPLETED` | The turn chain settled with an answer |
| `TASK_STATE_FAILED` | Turn error, with a safe error code |
| `TASK_STATE_CANCELED` | `CancelTask` cancelled it through the turn scheduler |
| `TASK_STATE_REJECTED` | Grant revoked, federation inactive, or a limit exceeded. A message that a limit rejected started nothing; repeating it with the same ID gives the same task, for a day |
| `GetTask`, `ListTasks` | Read from `a2a_tasks`, scoped to the principal before any query. A page of `ListTasks` can be shorter than asked for, or empty, when a task changes its state while it is read; the page token says whether there are more |

**Settlement.** A task covers the admitted turn and its automatic
successor turns (output-limit, tool-call and time-limit continuations).
The scheduler hands a turn over to its successor in the transaction that
completes it, and records the successor's request ID in the outcome
(`DirectTurnStore.handoff`). So the turns of a task form a chain in
`direct_turn_requests` that starts at the task's
`direct_turn_request_id`, and only the end of the chain decides:

- `cancelled` is `CANCELED`; `failed` and `ambiguous` are `FAILED`;
  `absorbed` follows `absorbed_by_turn_id`;
- `completed` with a handoff goes on; without one, the canonical Intaris
  events of the chain's turns give the final assistant message and what
  the turns presented. Text before a tool call and what an interrupted
  stream left behind are no answer. An assistant message that the output
  limit cut off is marked `output_limit_reached` and continues in the
  next one. If nothing continues it, the task is `FAILED`.

Every replica settles the tasks whose turns it hears of, and a leased
reconciler those that nobody settled for 30 seconds, also while
federation is inactive. Both use the same
function, which changes only an open task, so it can run at any time and
more than once.

**Turn boundary.** Before every turn of an A2A conversation, also a
continuation or one that another replica takes over, and before anything
of it is recorded, the scheduler asks the owner of `a2a_tasks`. It reads
the access, the owner's blocks and a requested cancellation again and
refuses a turn that is not the end of an open task's chain. The owner
cannot start a turn in such a conversation, and goals, loops and hooks
do not run in it.

Each change of the state bumps `version` and writes a `resource.updated`
outbox event for the caller's instance. A new task has version 1 and no
event, because the answer to `SendMessage` carries it. While a task is
open, its metadata (section 6.5) needs the same access as `GetTask`.
Afterwards its person can always read how it ended.

**Results.** `GetTask` returns only the final assistant message as text
parts and the recorded deliverables and attachments as artifacts with
file parts. A file part carries a URL under
`/a2a/v1/agents/{agent_id}/tasks/{task_id}/files/{artifact_id}`, readable
only with a signed request by the task's principal, and only for
artifacts in that task's `artifact_ids`. Intermediate assistant text is
no part of it.

**Streams.** `cognis/core/a2a/task_streams.py`. The first event is the
task. Then come, as they happen, updates of the state and of the text, and
last the files and the final state with the answer, exactly as `GetTask`
returns them. A stream never changes a task. One that breaks loses nothing
but what could have been seen meanwhile, and the next one begins with
everything as it is then.

*The text* is an update of the artifact `draft`, marked with the extension
`https://cognis.run/a2a/draft/v1`. With `append` it adds to what was sent,
without it it replaces everything, also with nothing. The answer itself is
only in the message of the final state, so a caller that does not know the
extension can ignore the artifact.

A model says whether it calls a tool only after its text. While it writes,
nobody knows whether the text is the answer or a remark before the next tool.
A person here who uses a shared agent sees all such text live, so a remote
person sees it too, with one difference in `cognis/core/a2a/live_answers.py`:

- the first 240 characters of every model response are held back. A response
  that ends without a tool call is sent whole. So a short remark before a
  tool never leaves A;
- a longer response is sent while it is written. If it then calls a tool or
  is given up, A takes the text back with an empty update, and K removes it
  and stores nothing of it;
- the agent is told that the person can see its text while it writes, and to
  write nothing before a tool call that this person must not see.

The remaining risk is in section 14.2. Reasoning, the names, arguments and
results of tools, and other conversations are not in this text. They have
other ways inside A, and a stream reads none of them. Its only sources are the
task's row, the text above, the fixed progress words, and the question.

*Access and limits* are those of the document streams (section 10.1), and
`cognis/core/federation/streams.py` is the one place for both. Before every
part, at least every 15 seconds, and again while a part waits for a slow
connection, A asks whether the person may use the agent. A revoke ends the
stream at once; a block, `off`, a disabled owner and a disabled agent within 15
seconds, or before the next part if there is one earlier. Per replica: 16
streams per person, 128 per instance, 512 altogether, one hour each, and one
per person and task (a new one ends the one before). Above that
`SubscribeToTask` answers 429, and `SendStreamingMessage` answers with the
task alone and ends, because the message is accepted. While a stream waits it
holds no database session.

*A task whose person lost the access* is stopped, like with `CancelTask`, together with
its question, and ends as `TASK_STATE_REJECTED` with the code `access_ended`.
`A2ATasks.guard`, one leased loop, asks the same predicate for every open task as soon
as anything for another instance is committed, and every 10 seconds. So a revoke, a
decline, and a changed role stop it at once, and a block, `off`, a disabled owner or
agent, and an agent that left its project within 15 seconds. A turn that takes long to
end holds up no other one. When the controller with the lease dies, another one takes
over after the lease ran out. The owner sees a stopped turn, and what it did before
stays.

*A slow reader* gets fewer and larger parts: each part is made from the text
as it is at that moment, and the turn never waits for anybody.

*Replicas.* The replica that runs the turn passes the text on over Redis, all
of it, a few times a second, and answers one that begins to read later. Who reads
asks again every 5 seconds, because Redis can lose a message, also one that
takes text back. When the writing replica is gone, nobody answers, and its last
text stays until another one takes the turn over or the task ends. A replica
that takes a turn over takes back what the lost one had written, and what that
one still sends is ignored: every text carries the fencing token of its turn.
States and questions come from the database. Without Redis only the replica that
runs the turn can show text; everything else works.

**Questions.** An agent asks with `request_user_input`, as locally. The
question is a notification of A (`agent_question` without `question_routing`)
that nobody on A sees or can answer. `question_id` in the task's row names it.

- Only a caller that sent the extension `https://cognis.run/a2a/questions/v1`
  in `A2A-Extensions` with its message is asked. For anybody else the tool
  does not exist, and the agent ends its turn with the question.
- The status message has the question twice: as text for whoever reads it, and
  as data for a form: `question_id`, `questions` as in
  `cognis/core/question_sets.py`, `context`, and `expires_at`. At most 20
  questions with 50 options each and 32 KB altogether. The agent is told when
  it asks more.
- A message with the `taskId` answers it, with data (`question_id`,
  `answers`) or in words. Words can come with the `question_id` as well, and K
  always sends it, because the next question can be open already when they
  arrive. The first answer counts. A repeated one, with the same `messageId`,
  returns the task and continues nothing, also while the first is still being
  recorded; the same ID with another answer is a conflict. An answer that does
  not fit the question is refused and can be given again. Access is checked in
  the transaction that takes the answer. The end of a share, a membership, a role, an
  assignment or a consent waits for that transaction. A block, `off`, and a disabled
  owner do not, so an answer that is being stored right then still counts, and the
  task is stopped as below.
- What the person answers reaches the agent inside the frame for untrusted
  content, like everything that they write.
- The question ends as one here: with its answer, with the time that
  `session.step_request_questions_timeout_seconds` gives, with a cancellation,
  or with the turn. After a crash the replica that takes the turn over waits
  for the same question. If a controller stops while it records an answer, the one
  that waits for it finishes that after 30 seconds. An answer counts from the
  moment when A noted it, under the access of that moment, and no other answer can
  replace it. So one that arrived before a revoke can still reach the agent; the
  person hears nothing of what follows. An answer that A refused is not finished.
- A task that waits for its person does not count against
  `federation.a2a_max_concurrent_tasks_per_agent` for other people.

**Approvals stay with the owner.** A guardrail escalation, a credential
request and a sign-in go to the agent's owner as in every other conversation
of the agent. The caller reads that the agent waits for its owner, and nothing
else.

**Limits**, enforced in the database under locks on the agent's and the
principal's rows:
`federation.a2a_max_concurrent_tasks_per_agent` (default 2) and
`federation.a2a_tasks_per_principal_per_hour` (default 30). Inference
cost is the owner's and is reported in Usage under purpose `federation`.

The implementation uses the official `a2a-sdk` (Apache-2.0, pinned to a
minor version) behind a thin adapter in `cognis/providers/a2a/`. Cognis
verifies the federation token before the SDK sees the request. The SDK
owns the messages, their parsing and validation, and the error format.
Its request dispatcher is not used: it reads the request itself and logs
parser errors, which quote what a person wrote.

### 11.4 Client: calling a remote agent

On K, an accepted inbound item of kind `agent` makes the remote agent a
target in two places:

- **People:** a chat in the normal chat list ("Travel · @alice@a.example").
  The conversation is local to K (`context_type="a2a_remote"`); K records
  what the person sent and what came back in its own Intaris session.
  Sending a message starts a scheduler turn that sends the A2A message
  and waits. Meanwhile the chat shows what the agent writes and what kind of
  work it does, and it asks what the agent asks. Stop maps to `CancelTask`.
- **Agents:** `agent_conversation_create` and `agent_conversation_send`
  accept the remote agent as `agent_id`, using its stable local alias
  `fed_<item_id>`. The managed link behaves as for local agents: `wait`
  blocks on the task, and `wait=false` notifies the parent when the task
  is terminal. The conversation keeps the type of every managed
  conversation (`agent_work`), by which links, notices, lists and
  permissions recognize it.

**Conversation.** `cognis/core/a2a_remote.py` says what such a
conversation is: its `agent_id` is the built-in agent `system:remote`,
which stands for all agents elsewhere, has no tools and never runs. Which
one answers is in the context (`a2a_remote`: item, the agent's ID on A,
and cleaned copies of its name and owner). Nobody has access to
`system:remote`, so only `cognis/core/a2a/accepted_agents.py` and the two
tools can create such a conversation, and only for the person whose item
gives access. It is always private. What needs a model or tools of K is
refused there and not offered in the UI: slash commands (a message that
looks like one is sent as it is), profiles, chat modes, goals, loops,
hooks, forks, side threads, projects, recordings, and turns that start by
themselves. The chat is named after the person's first words.

**Where the agent is.** The metadata of an active agent grant
(section 6.5) carries `agent_id`, the agent's ID in the paths of A's A2A
API. K keeps it with the item.

**What K sends** is one `SendMessage` with the text and the files that the
person or agent chose for this message, as `raw` parts, and the
`contextId` that A gave. At most 100,000 characters and 10 files with
10 MB together (`cognis/core/a2a/messages.py`, used by both sides). A
decides from the content what a file is, keeps it as an attachment of the
turn, and refuses files by address. A local agent can attach only what it
may read itself, and only files that belong to its person.

**Tasks.** `a2a_remote_tasks` on K (metadata only): `task_id`,
`local_conversation_id`, `item_id`, `remote_agent_id`,
`direct_turn_request_id` (unique), `turn_id`, `message_id`, `context_id`,
`remote_task_id`, `state`, `error_code`, `question_id`, `result_ref`,
`cancel_pending`, `next_check_at`, `checks`, `contacted_at`, `version`.
`cognis/core/a2a/remote_tasks.py` owns every change, compare-and-set on
`version`.

| State | Meaning |
|---|---|
| `sending` | Not known to be accepted. It may have arrived |
| `waiting` | A has a task for it |
| `settling` | Its result was claimed and is being written into the conversation |
| `completed`, `failed`, `canceled` | Over. `canceled`: nobody here waits any more |

- The turn scheduler runs the turn as any other: admission, order, Stop,
  recovery after a crash, and settlement of the turn and of a managed
  link stay with it. Only instead of the agent loop it calls
  `RemoteTasks.run_turn`, which returns the answer or a reason. No model
  of K is called, so usage counts nothing.
- `messageId` is derived from the durable request of the turn and stored
  before the first send. So a turn that runs again after a crash sends
  the same message, and A answers with the same task. A person who
  retries a turn that failed because A did not answer also sends the same
  message; after any other failure it is a new one.
- One leased worker asks A about every `waiting` message (`GetTask`): at
  once when a `resource.updated` event about the task arrives, otherwise
  after 5 seconds, doubling to 5 minutes. Only the worker writes a
  result: it claims it (`settling`), appends one assistant message with
  an idempotency key made of `a2a_remote`, the row's ID and `result`, and
  marks the row `completed`. If it dies between, the next one first looks
  for the message in the session.
- The waiting turn reads the row again on a cluster signal and every 5
  seconds. It never writes a result.
- **Stop.** The scheduler records a Stop on the turn's request. The
  worker claims a result in a transaction that locks this request, so
  the order in the database decides: the turn ends with the result, or
  the result is dropped. A stopped message is cancelled on A
  (`CancelTask`), also when A's answer to `SendMessage` arrives after the
  Stop.
- **A deleted conversation.** Deleting or archiving a conversation ends its
  session, so nobody waits for the message and there is no place for its
  answer. The next look of the waiting turn or of the worker ends it as
  after a Stop: it is cancelled on A, its open question is taken back, and
  the turn ends as cancelled. A database that does not answer says nothing
  about the conversation, so then the look is repeated. After a purge, the
  row stays for at least an hour after its last change, because the message
  can still be on its way and only its answer names the task to cancel.
- Two gaps are accepted. If A's answer to `SendMessage` never arrives
  after a Stop, because it was lost or the controller died, nobody on K
  knows the task, so A finishes work whose result is dropped. Sending the
  message once more to learn the task could start what was stopped. If
  the controller dies between the claim of a result and the end of the
  turn, and a Stop came in between, the recovery ends the turn as stopped
  although its answer may already be in the conversation.

**What the person sees meanwhile.** While a turn waits for an accepted
message, it also holds `SubscribeToTask` open, if the agent's card says
`streaming` (`cognis/core/a2a/remote_streams.py`; K remembers the card for 10
minutes). Everything it hears is only shown. The result and a question come
from the worker with `GetTask`, as without a stream; a stream only makes it
look at once. So nothing depends on a stream:

- K sends with `SendMessage` and then subscribes. A lost stream is repaired
  with the next `SubscribeToTask`, after 1 second, doubling to 1 minute until a
  stream lasted for 10 seconds. No message is sent for it. K shows the last text
  for 3 seconds more. If no stream says by then what the text is now, K removes
  it, because A can have taken it back. For a text of several hundred thousand
  characters that takes some seconds longer, because K cleans and shows such a
  text less often, and the last piece can still appear in that time. What the
  agent does right now leaves the page with the stream, and the next one begins
  with it.
- The first text of a stream is all of the text, and K replaces what it showed
  before. So no text appears twice.
- An instance or agent without streams works as before, and so does a turn
  that finds no free place: K holds at most 16 streams per person, 128 per
  instance and 512 altogether on one replica, each for about an hour.
- K shows the text through the normal chat frames, as the running message of
  the turn, with the same mark as the stored answer. K cleans all of the text
  again for every change, because a link or markup can arrive in pieces. The
  page changes at most five times a second, and less often when cleaning takes
  long, so that this costs K at most a tenth of a processor for a stream.
  Section 6.7 limits the reading.
- Of the progress K shows only words that it knows, and "a tool" for any other.

K stores only the final answer, never the text on its way. So a Stop, a failure, a
lost access or a crash leaves nothing of it in the conversation. For a Stop this is a
difference from a chat here, where what the person could read stays: A can take the
text back in the same moment, and K hears that only later. The browser keeps such
text in no device storage after the turn. K's replicas tell each other the text over
Redis, but the frame that Redis keeps for late readers is without it. So K repeats
every 5 seconds what the person sees, also when that is nothing, for pages that were
opened on another replica or missed a change. A replica forgets the text in its own
memory when the turn ends or leaves it, and without Redis also when the last page is
closed. If a page closes in the moment in which a frame is built, that frame can stay
in memory until the next turn of the conversation or a restart; nobody is shown it.

**Questions of the remote agent.** The worker asks them here
(`cognis/core/a2a/remote_questions.py`) as an ordinary question of the turn. So
the person of the chat gets it, or the agent that called the remote one, which
answers with `answer_question` or passes it on with `forward_question`.

- The text of a question passes the rules for foreign text, and an agent reads
  it inside the frame for untrusted content. K gives the questions and options
  its own IDs; the notification keeps what they stand for.
- The row's ID and A's question ID make the ID of the notification, and that
  one makes the `messageId` of the answer. So a question that is read twice is
  asked once, and an answer that is sent twice continues once. K repeats an
  answer until A says that it took it.
- A question that nobody answers ends when A goes on without the answer. K
  takes it back then, and also when the turn, the share or the conversation
  ends. Ending the work instead of answering stops the turn like Stop.
- A question that K cannot show ends the work: K cancels the task on A and
  the turn says that the answer was unusable.

**Nothing waits forever.** An unanswered message is repeated for 2
minutes, and so is one that A refuses with an error because the context is
busy or a limit is reached. A task that A rejects, for example because its
agent already works on enough others, is an answer: the turn ends at once
and says why, and trying again sends a new message. An accepted message is
given up when A is silent for an hour, or after a day; the second one is
cancelled on A.

**Access.** The item is asked again directly before every request, and by a
waiting turn every 5 seconds. A decline, a revoke, a block, `off`, and
`allowlist` for an instance that is not trusted end the turn. No further
request starts; one that is already being made is not called back. That
includes `CancelTask`: K may not ask there any more, so A stops the task by
itself and refuses every later turn of it (section 11.3). It is the same when the person's account is deleted.
The conversation stays readable.

**What comes back.** The final answer passes the rules for foreign text
(section 10.2) before K stores it, and the page shows the message as
foreign: no picture loads, no diagram with links or scripts is drawn, and
nothing in it acts on K. The answer's files stay on A: the message has
their names and references (`<task_id>.<file_id>`), which open in the
viewer for shared documents and are read with a signed request each time.
Such a file has only its content: no live updates, discussion, chat,
recording, or star.
What K itself says about a failed turn is one of a fixed list of texts.
Neither the text of A nor its reasons appear in one.

A local agent gets the answer only as the result of a tool, inside the
normal frame for untrusted content: of `agent_conversation_create`,
`_send`, `_wait` and `_get`, or of `read_conversation_messages`, which
names the instance that wrote it. `summarize_conversation` keeps the
answer in a frame of its own, for the model that summarizes and in the
summary that is made without one. Notices, the summary of a managed
link, the background status and the list of targets in the tool
description contain fixed words of K instead, and not the name that A
gave the agent. `artifact_read` reads a file by `fed_<reference>`.

### 11.5 Client: agents outside Cognis

A person adds an agent that speaks A2A 1.0 by the address of its Agent Card.
From then on it is a remote agent of that person as in section 11.4: the
conversation, the turn, the states, Stop, questions, streams and the rules for
foreign content are the same code. This section says only what is different.

`external_agents`: `external_agent_id` (`fxa_…`), `owner_email`, `name` (the
person's own), `origin`, `card_target`, `card` (what is kept of the card,
cleaned), `card_problem`, `card_read_at`, `access` (what the person confirmed),
`local_conversation_id`, `version`, `created_at`, `updated_at`, `removed_at`.
`cognis/core/a2a/external_agents.py` owns it. Nobody shares such an agent, so
there is no grant, no principal and no signed request: that the person
confirmed it is the whole authority. Its alias for local agents is
`fed_<external_agent_id>`. In lists and chats its host stands next to its name.

**The card.** `POST /api/v1/external-agents/preview` reads it and stores
nothing. A bare host stands for `/.well-known/agent-card.json`. Usable is a
card with protocol version 1.0, the binding `HTTP+JSON` or `JSONRPC`, an
endpoint at the origin of the card, no required extension, and one of the ways
to authenticate below. K sends no credential with this request and does not
read extended cards. The person sees the name, description, provider, skills
and host, what the agent takes and whether it streams, and every way in with
the place that gets the credential.

`terms` is a hash of the origin and the ways in. Adding and confirming carry
the `terms` that the person saw. Every card that K takes a way in from is
compared with them, so nothing is stored that the person did not see.

**Ways in.** None, HTTP bearer, an API key in a header, or OAuth 2.0 client
credentials (`cognis/core/a2a/external_credentials.py`). Stored is a
`$credential:` reference, never a value. The value is read for every request.

- A credential goes to the origin of the card and nowhere else, and client
  credentials go to the token endpoint that the person confirmed. No request
  follows a redirect, and an endpoint elsewhere makes the card unusable.
- An API key cannot go into a header that says how a request is read or where
  it goes (`Host`, `Cookie`, `A2A-*`, …). A value that would end a header is
  refused.
- K keeps an OAuth token in memory only, for at most an hour, and asks for a new
  one when the agent refuses it before its time. The mode and the lists hold for
  the token endpoint too.
- A credential that its owner bound to another website (`domain` or `origin`) is
  refused, when it is chosen and before every request. This holds for the
  credential of a client ID as well. So a value for another
  website that is stored later under the same ID does not go to the agent.

**An agent that adds an agent.** The person's agent has `external_agents`. A page
or a card can tell it whom to add, so it decides less than the person:

- it can choose only a credential that it was granted. Without a grant it
  hears the same for every reference, also for one that does not exist, and
  nothing is read;
- that credential also has to be bound to the origin of the card. With OAuth it
  has to be bound to the token endpoint and to the origin of the card. The
  second one gets only the token, but otherwise a card could name the token
  endpoint of somebody else and collect tokens for it. `web_fetch` has the same
  rule for logins;
- otherwise the agent is added without a credential and waits for the person,
  and the tool says why. The person can choose any credential of theirs.

**A card that changes.** K reads the card again before a request when it is
older than 10 minutes. Names, skills, bindings and paths at the same origin just
change. If the agent asks for another way in, another token endpoint, another
header or more scopes than the person confirmed, or if its card cannot be used
any more, nothing is sent, turns end with `remote_agent_needs_review`, and the
agent shows `review` until the person confirms the new card. No tool can do
that. An agent that asks for less gets less, and one that asks for nothing gets
no credential. A card that is repaired works again by itself.

**Repeated messages.** An agent outside Cognis does not have to recognize a
`messageId`. The specification says only that it may, and the official SDK does
not: its `DefaultRequestHandler` (`a2a-sdk` 1.4.1) makes two tasks and runs the
agent twice for the same `messageId`. So K never sends a message again by itself
if it may have arrived, also not after a crash (`may_have_arrived_at`):

- it repeats only what certainly did not arrive or was not accepted: no
  connection, 429, 503 with `Retry-After`, or once a 401 for an OAuth token, with
  a new one. A 404 ends the turn, because K
  cannot tell a lost conversation from anything else, and without its
  conversation it would be another message;
- the answer to a question is a message like any other (`answered_question_id`).
  If it may be lost and the agent still asks the same after about ten minutes, or
  if the agent refused it and asks the same with the next look, the outcome is
  unknown. An agent made with the SDK that works without a word
  still shows its question. Once it does something, the words are gone, so an
  agent that asks without words has the answer;
- if the task is known, the worker asks about it;
- otherwise the turn ends with `remote_agent_outcome_unknown`. The person reads
  that the work may have been done, and retrying sends the same `messageId`.
  An agent that called it gets a result that is marked as uncertain, no offer to
  retry, and the ledger of the turn refuses the same call again.

**Answers.** An agent can answer with a message instead of a task. Nobody can ask
for that again, so the turn that gets it writes it, after the same claim as the
worker's. The files inside it are kept as attachments of the person's chat, and
open like all others as long as the agent was not removed. They are temporary
until the answer is noted, so a crash before that leaves none behind. K waits up to 10 minutes for the answer to `SendMessage`, because such
an agent answers only when it is done. There are no events, so K asks about a
task after 5 seconds, doubling to 30 seconds. The text of an answer is that of
the last message and of the results, each once.

**Files.** K sends files inside the message, if the card or one of its skills
takes their type; otherwise the turn ends before anything is sent. A file in an
answer is opened by asking for the task again. An address at the origin of the
card is read from there. One elsewhere is never fetched: the message says how
many files it has that cannot be opened here.

**Questions.** `INPUT_REQUIRED` has no form without the extension of section
11.3. The text of the status message becomes one question with a free answer,
which goes back as the text of a message with the same `taskId`.
`AUTH_REQUIRED` ends the turn, because nobody here can sign in there.

**Streams.** K follows `SubscribeToTask` if the card says `streaming`. The text
of the results is shown while it is written, up to 1,000 results in the order in
which they began. The extension for drafts does not exist there, so no text is
taken back.

**Ends.** The access is asked before every request, as for a share: the agent
is still there, the account is active, federation is active toward its origin.
Removing it ends what runs. Its conversations stay readable, and the row goes
once no message refers to it.

### 11.6 Server: programs outside Cognis

The owner of an agent issues an **access key** for it and gives it to a program.
The key is a principal of its own, next to federated people (section 7.1): it is
no person, has no profile and no `users` row, is in no directory, and cannot be
picked where people are picked. It opens the A2A routes of its one agent and
nothing else. Documents, channels, projects and `/federation/v1` need a signed
request, which a key can never be.

`agent_access_keys`: `access_key_id` (`fak_…`), `agent_id`, `owner_email`,
`name`, `secret_hash`, `step_profile_id`, `returns_documents`, `origin`,
`expires_at`, `revoked_at`, `last_used_at` (to five minutes), `created_at`.
`cognis/core/a2a/access_keys.py` owns it.

**Issuing and showing** are two steps. `POST …/agents/{id}/access-keys`, or
`access_key_issue` of `manage_agents`, creates a key without a secret. The
secret is made when the owner looks at it (`POST …/{key_id}/secret`), in the
answer to that request, once. Only a session of the owner can do that, not an
API key, and no tool does. So a model, a log or an event never has it, also when
an agent issued the key. A key that nobody looked at does not work.

The secret is `cak_<32 hex digits>_<43 characters>`. The digits name the row, and
the rest are 256 random bits, so SHA-256 is enough for `secret_hash`. An agent can
have 50 keys. The tools and documents of a key start with what people on other
instances get from the agent (section 11.2), and can be chosen for each key.

**Who asks.** A bearer token that begins with `cak_` is a key; every other request
goes the way of section 6.3, as before. `cognis/core/a2a/key_gate.py`:

- Keys are independent of federation: they work in every `federation.mode`, with
  any list of trusted instances, and without a federation key of this instance. The
  administrator setting `a2a.access_keys_enabled` (default on) turns them off; then,
  and while this instance has no public HTTPS address, the answer is 404, as for
  everybody, and no key can be issued (409 `access_keys_disabled` or
  `no_public_address`). Requests signed by other instances keep the rules of
  section 6.3.
- A missing, wrong, expired or revoked key, a key of another agent, an agent that
  does not exist, a disabled owner and a blocked origin get the same 401.
- The owner's key list says why a key does not work (`unavailable_reason`:
  `access_keys_disabled`, `no_public_address`, or `origin_blocked` for a key whose
  origin is on `federation.blocked_instances`).
- The hash is compared in constant time, also when there is no such key.
- Wrong keys: 60 a minute per client network and 10 a minute per key, on each
  replica. Whoever is over that is refused before the key is looked at. One old key
  that a program keeps using reaches its own limit first, and does not lock out
  others at the same address.

A key never opens an agent through a project (section 12), also when the agent takes
part in one: `RemoteAgents.authorize` asks the key before it reads the name of an agent of
a project, and `authorize_again` refuses work for a project to a program. So it gets nothing
of the project: no context, skills, knowledge bases or chats.

**What it allows** is one more case of the check of section 7.2
(`RemoteAgents.authorize` asks `AccessKeys.authorize`), for every request, every
part of a stream, every turn and every push: the key is not revoked or expired,
access keys are on, its origin is not blocked, the owner is active and still owns the
agent, and the agent is enabled (`FederationState.program_refusal`). The rest of section 11.3 holds with `fak_…` in the
place of the principal: conversation, memory subject
(`<access_key_id>@federated.invalid`), profile, limits, executor rules (audience
`federated`), Usage, and what a caller can see. Two keys share nothing, also when one
program has both.

Differences from people on other instances:

- `SendMessage` answers when the task is over or asks something, as A2A says, unless
  the request has `returnImmediately`. After 50 seconds it answers with the task as it
  is, because common proxies give up after a minute.
- There are no events to its instance. It asks, follows a stream, or gets a push.
- It does not hear which tools the agent uses, or that the work waits for a decision of
  the owner. For it, the task is just `working`.
- A question for the caller exists only with the extension of section 11.3, as for
  everybody. Without it the agent ends its turn with the question.
- When a key stops working, its running work stops like that of a person whose access
  ended (`A2ATasks.guard`, section 11.3): at once after a revoke, and within 15 seconds
  after everything else, such as the end of its time.
- The binding is `HTTP+JSON` only. A client of the official SDK has to list it,
  because without a list it speaks only JSON-RPC.

**Push notifications.** `cognis/core/a2a/pushes.py`, `a2a_pushes`: `task_id`,
`config_id`, `access_key_id`, `target`, `sealed`, `sent_version`, `attempts`, `next_at`,
`created_at`.
A key that has an `origin` can set up to 5 addresses per task, with
`CreateTaskPushNotificationConfig` or with the message. Without an origin the card
says that there are none.

- The address is HTTPS and at exactly the registered origin. Only the path is
  stored, so an address elsewhere cannot come out of the database either. The
  request goes over the transport of section 6.4, which checks the resolved address
  for every connection and follows no redirect. It needs no federation key: an
  instance without one still builds that transport (`FederationService.program_client`).
- The body is a `statusUpdate` with the task ID, the context ID and the state. It has
  no text, no name and no key. The program asks for the rest with its key.
- `token` and `authentication` of the program are sent back to it with each push.
  They are encrypted with a key derived from the secrets key, bound to the task and
  the address, and never shown again.
- One leased worker sends the newest state, at least once, at most 16 at the same time
  and 4 per key. Every key has its own turn: the one that waited longest is next, and
  nobody gets a second push while somebody else waits for the first. So it does not
  matter how many addresses another program has, or whether its server answers. Any 2xx
  is a delivery. A failure is repeated after 10 seconds, doubling to 10 minutes, and
  after 12 attempts the address is forgotten.
- The access is checked before every push, so none begins after a revoke, also none that
  says that the work was stopped. One that was on its way already can still arrive. An address goes away with the final state.

## 12. Federated project participation

Use case: add `@karel@k.example` to a project.

The project works for Karel as for a member here, except where the boundary
between instances makes a difference unavoidable. The guide names every
difference.

A `federation_grants` row of type `project` gives Karel a role in the project:
`viewer` or `member`, with the meaning that the role has for people here
(`core/project_access.py`). `manager` is not offered: managing touches
membership, sources, and what other people own, and needs a local account. A
request for it gets `remote_manager_unsupported`. Only the project owner adds
people, as for people here.

| In the project | Karel |
|---|---|
| Documents and apps | Everything that a person with this role opens here, with the same comments, actions, live updates, and document chat (section 10) |
| Shared chats | Reads them live and read-only: messages and their documents, no reasoning, no tool calls or results |
| Shared tasks | Reads the same summary, status, and results as a member who did not create the task |
| Project agents | As `member`: chats with them and calls them from his own agents, through A2A (section 11) with the project as context |
| His chats with project agents | Shared with the project by default, with the same **Shared** / **Private** switch as here. Shared ones appear in the project under his name and handle |
| Skills and knowledge bases of the project | Used by the project's agents when they work for him |
| His own agents | Read the project's documents, chats, and tasks for him, as foreign content (section 10.3) |
| Activity, unread marks, notifications | As for a member |

Private chats and tasks, documents of a personal app setup, schedules, sources,
workflow bindings, settings, and executor details do not leave A. Membership is
visible to him as names and handles, never as email addresses, and everybody in
the project sees that he is on another instance.

### 12.1 Access and reading

**One predicate** (`cognis/core/project_readers.py`). `RemoteMember` is a person
on another instance with the role of their grant. It goes through the functions
that decide for people here: `can_read_conversation` and `can_read_task` in
`core/project_access.py`, the queries of `store/project_queries.py`, and the
project part of document access. There is no second rule for remote people. Every
request reads the grant again, so a change of role, visibility, or project takes
effect with the next one.

A project grant is checked like every grant (section 7.2), and the project must
be active and still belong to the person who added Karel. Archiving or deleting
the project revokes its grants in the same transaction.

Other instances read a project below `/federation/v1/projects/{grant_id}`
(`cognis/core/federation/project_api.py` has the models of both sides):

| Request | Answer |
|---|---|
| `GET` | Name, description, picture, role, people with handle and role, and for a `member` the agents |
| `GET /picture`, `/agents/{id}/picture` | A re-encoded picture |
| `GET /documents`, `/documents/{id}` | Documents, newest first, or the metadata of one |
| `GET /chats`, `/chats/{id}` | Chats, or one chat with a page of messages (`before=` for older ones) |
| `PUT /own-chats/visibility` | Shares his chats with agents, or makes them private, and names those that exist |
| `POST /leave` | Ends his access and makes his chats private |
| `GET /tasks`, `/tasks/{id}` | Tasks, or one task with its result and files |
| `GET /events` | The event stream (section 12.2) |

- Lists have pages of 50 and an opaque cursor. A page of messages ends before 2 MB,
  and one longer message is cut. A project shows at most 500 people and 200 agents.
- A document of the project is an ordinary shared document. Its requests go to
  `/federation/v1/documents/{grant_id}-{document_id}/…` and give what section 10
  offers, for a viewer as well, as here. One that only a chat or task of the project
  shows can be read and nothing else.
- A document whose owner's account is disabled stays readable and can be discussed, as
  by the members here. It gives nobody elsewhere `act`, because actions, uploads, and
  the document's chat work in the name of its owner.
- Of its older revisions Karel opens those that a member here opens: each one is decided by
  its own project (`projects.revision_access`), and so are its comments. A revision that is
  not in the project, because it is older than the rule that all revisions of a document
  have one project, answers like one that does not exist. A comment on it can still make
  his page read the discussions again, as it does for members here: the news about
  discussions names the document and no revision.
- Private notes on items are for the people of the document's project, so Karel gets them
  too when he opens the document in the project, and somebody who has only the document does
  not. The note stores its author as
  `current_actor()`: `user:<email>` here and `federated:<principal_id>` for Karel, who edits
  and deletes his own like everybody. `core/item_notes.py` gives K the text, the time and
  the name and handle of each author, and marks his own. An author who has none, such as a
  disabled account, is "Someone". Readers on A see the name and handle of authors on other
  instances. The agent of a document's chat reads what the person it answers may read.
- An ID from another project, of a private chat or task, or of another person answers
  404, exactly like an ID that does not exist. A file in a message that he cannot read
  has neither its ID nor its title.
- The summary of a task's result comes with the task, not in the list, because it can be
  long.
- A chat message has its author, text, time, and documents. `api/shared_chat_transcript.py`
  builds it from the durable transcript and names what it takes, so a new kind of
  transcript item is not shown until somebody decides about it. Tool calls are left out,
  although members here see them: their arguments and results name paths, hosts, and
  content of systems that are not in the project.

### 12.2 Live

The project uses the event stream of section 10 (`streams.py`), with one
stream for the whole project (`project_events.py`). An event names only the parts
that changed: the project, documents, chats, or tasks, and the chat or task if it is
a single one. K reads the rest and keeps no copy.

- A does not pass on what happened. When something may have changed, the stream reads
  the project as Karel sees it, through the reads of section 12.1, and compares
  digests with what it told before: of the first page of each list, and of the number of
  chats and tasks, so that one that is hidden further down counts too. So activity in a
  private chat or task does not show, not even in the time of a sign of life.
- Messages, turns, tasks, and documents wake the streams of their project, on every
  replica. Other changes, such as a new name or a changed visibility, show at the
  next regular look, after 15 seconds at the latest. Changes of the next 3 seconds
  become one event.
- One case has no event: something far down in a list is hidden while something else far
  down is shown. The page therefore also reads the chat or task that is open once a minute.
  A document that goes from the project further down than the first page stays in a list
  that is open until it is loaded again. Opening it checks the access.
- The end of access works as in section 10. A removal, a decline, archival, and deletion
  end the stream at once; a block, `off`, and a disabled owner within 15 seconds.
- Per replica: 16 streams per person, 128 per instance, 512 altogether. They count apart
  from the streams of documents, because one look costs more. The gauge is
  `cognis_federation_project_streams`.

A new role and the result of a task of the project notify Karel as they notify a
member (`federation.share.updated`, `federation.project.result`). The
notice about a result says only that there is one. `project_result_recipient_allowed`
decides who gets it, for people here and elsewhere.

### 12.3 Agents

Exposed are agents that are shared with members
(`project_agents.shared_with_members`). One that belongs to somebody other
than the project owner also needs that person's consent
(`project_agents.shared_with_remote_members`), because it spends their inference
and works on their executor. Only the owner of the agent can give it, in the
project's **Agents** tab, on the agent's page, or with `assign_agent_to_project`.
When this owner blocks Karel or his instance, the project does not offer him the agent.

- Karel's instance calls the agent at `/a2a/v1/agents/{grant_id}-{agent_id}`. The
  role, the assignment, and the consent are read for each request and again before
  each turn. The task remembers its project (`a2a_tasks.project_id`).
- Live answers, `SubscribeToTask`, and questions work as in section 11.3, with the access of
  the project. When the membership, the role, the assignment, or the consent ends, the stream
  and the task end as in section 11.3. K asks for the project as soon as A answers 404 for the
  task. When the project is there and does not name the agent any more, K ends its turn and
  takes the question back. A 404 alone can come from something in front of A, for example
  while it restarts, so then K waits as for any other agent (section 11.4). It also waits when
  a project offers more agents than its list holds (200).
- An agent always runs as its own owner, on that owner's executors with the rule
  for the audience `federated`, under its federation step profile. In a project,
  `system:federation` has `skill_load` and the knowledge base tools also on an
  instance where an administrator customized the profile before they became part of
  it (`PROJECT_TOOLS`). A profile that the owner chose is not extended.
- The turn has the project's description and instructions as context. Sources and
  workflows are left out. Of skills and knowledge bases it reaches only those that the
  project has (`WorkProject.only`, `KnowledgebaseAccessContext.project_only`), since
  it runs with the rights of the agent's owner, who has others. Skills that the agent
  loads by itself are a part of its instructions and stay.
- The conversation belongs to the agent's owner on A and to Karel on K, like every A2A
  conversation. Only Karel can share it. The agent's owner can always read it; K says so
  next to the switch.
- A chat that K shows as **Private** is private on A. Both sides keep who sees it:
  - K numbers each choice. The request and the first message of a chat carry the choice
    with its number, and A ignores one that is older than what it has. So the last choice
    counts on both sides, whatever arrives first.
  - K notes **Shared** before it asks A, and **Private** after A confirmed it.
  - K names the chat by its contexts and by messages whose answer got lost. While such a
    message can still arrive, up to three minutes after its last attempt, the change is
    refused (`message_on_its_way`).
  - A shows a new chat to the project when it admits its first message, not before.
  - Deleting a chat on K is its last choice (the highest number): A makes it private first,
    and no other window can share it after that, also when the deletion did not finish.
  - Hiding needs no access: after Karel was removed, A still lets him make his own chats
    private, and so delete them.
  - Without a confirmation from A, because it is silent or the two instances do not work
    together any more, K does not delete the chat (`still_shared_elsewhere`). Karel can
    decide to delete it only on K (`only_here`). Then K does not ask A, which goes on
    showing it.
  - Leaving with **make my chats private** ends the grant and then hides the chats, each in
    a transaction of its own. A message is admitted, and a choice carried out, only while
    the locked grant gives access, so nothing is shown after that. The request can be
    repeated and goes on where it stopped.

### 12.4 On the recipient's instance K

- The project is an incoming item (section 8.1). After it is accepted, it is in the
  list of projects and in the dock with its own name, the instance, and the people behind
  it, and opens in the normal project page. Tabs without content for him are not
  shown. The list and the dock come from the item alone, so an instance that does not
  answer delays nothing.
- K serves it below `/api/v1/federation/projects`. No database session is open while
  it waits for A. What comes from A is foreign content (section 10.2), and the
  browser contacts only K.
- The page watches the project over the WebSocket (`watch_shared_project`), and gets
  `project_changed`. All windows of a person share one stream from A, on whichever
  replica they are. A page whose connection to K was lost reads everything again, because
  the stream may have gone on for another window.
- `federation_project_marks` has what Karel noted for himself about a chat or document:
  until when he read it, the star, and his leave for custom views. A chat gets one when
  he opens it. It has IDs of A and
  no content; the title of a document is kept only while it has a star.
- His own agents use the project tools that exist (`list_projects`, `get_project`,
  `list_project_conversations`, `read_conversation_messages`, `list_project_tasks`,
  `get_task`, `artifact_list_recent`, `artifact_search`, `artifact_read`, …) with the
  item ID as the project ID (`cognis/tools/builtin/foreign_projects.py`). Only the
  person's own agent can, as for shared documents.

### 12.5 The other direction, and what stays different

Project agents can call Karel's agents once he has shared them (an agent grant
in the other direction). A project task for Karel's agent is an A2A task that a
project agent starts.

These differences are not avoidable:

- Karel cannot put a document that lives on K into the project; he shares it with
  the people in it. He cannot assign his own agents to the project on A, because
  they do not run there. He cannot continue the chat of somebody else as his own.
- He does not see tool calls in shared chats (section 12.1).
- In a shared chat he cannot comment on a message, search, or open the session details,
  because K shows a transcript that it reads from A, and not the chat itself.
- When an agent leaves the project, its work for him stops within seconds, as with every
  end of access. A turn of somebody on A runs to its end (`28-agent-sharing.md`).
- The owner of an agent can read his private chats with it (section 12.3).
- The agents use for him only the skills and knowledge bases of the project, not
  others that their owners gave them.
- Search covers the titles of chats and their newest messages, because K has no index of
  A's content.
- Documents have the differences of section 10.

## 13. Finding people

- `search_channel_targets` and `find_project_share_recipients`, and the
  share dialogs, which use the same services, return in this order:
  local users (existing behavior); federated principals this instance
  already knows (shared with, shared from, channel partners, A2A
  callers); people whom trusted instances list (section 13.1); and, for an
  exact handle query, a fresh profile lookup.
- Exact lookup calls `GET /federation/v1/profiles/{username}` on the
  remote instance, signed with `sub = instance`. It returns 404 unless
  the person exists, is active, and has `federation_discoverable` on.
  It is rate limited per instance.
- When the instance knows nobody, the handle is taken for a short handle
  (section 4.4). If it belongs to somebody here, the result says so
  (`local_username`) and holds no remote person. The local searches turn it
  into that username themselves, with the same questions and the same order
  of the answers: first the domain as an instance and the copy of its
  directory, then its WebFinger. They ask only when somebody here claims the
  short handle.
- Results carry the profile (display name, avatar, bio, instance, the short
  handle while it is confirmed) and a
  `target_ref` that agents pass to `agent_conversation_create_channel` or
  to share calls, exactly like local targets.
- A profile change sends `profile.updated` to every instance holding a
  grant, channel, item, or A2A task with that person, except items the
  person never reacted to (section 8.1). Receivers re-fetch a profile
  they have read before, or of a person with whom something is shared. A
  daily refresh of such profiles used in the last 30 days covers lost
  events.
- A profile is forgotten after 30 days in which nobody used it, unless
  there is an active grant for the person or an accepted item from them
  that its recipient reacted to. Other references keep only the row and
  the name. In particular an item that waits unanswered keeps no profile:
  what is requested later would otherwise differ and confirm that the
  item arrived. A person who was only found in a directory, whose profile
  was never read, is forgotten after a day.
- Remote avatars are fetched through
  `GET /federation/v1/profiles/{username}/avatar`, re-encoded locally to
  WebP (at most 512 px), and served from the local image store.

### 13.1 Shared directories

Instances that trust each other share a directory of the people who chose
it (`federation_listed`, section 4.3).

**Serving.** `GET /federation/v1/directory?after={username}`, signed with
`sub = instance`, returns `{people: [profile, ...], more}`: at most 100
profiles (section 4.3) in the order of usernames. `after` is the last
username of the page before.

- It answers only instances in `federation.trusted_instances` toward which
  federation is active, in both modes. Every other proven instance gets the
  404 of an unknown route, so it does not learn that it is not trusted.
- It lists active people with `federation_listed`, also when they are not
  discoverable by exact handle. An opt-out, a disabled or deleted account,
  and ended trust apply to the next request.
- Being served fixes the username (section 4.1), as a profile does.

**Asking.** The leased loop `federation-directory` reads the directory of
every trusted instance each hour and keeps a copy in
`federation_directory_entries`. So the directories work when both
instances list each other, and a part of a name that somebody types into a
search never leaves the instance. A complete handle still asks the instance
in it (section 13), but what its WebFinger says does not count when the copy
lists that person.

- A copy holds username, display name, and bio, cleaned like every other
  remote text. The avatar and the claimed short handle are left out: one
  would need a request, and the other a check (section 4.4).
- A copy is replaced as a whole, and only by a directory that was read
  completely. A person of another host, a repeated person, a page with more
  than 100 people, an oversized or malformed page, an empty page that
  promises more, and a directory that takes longer than 5 minutes end the
  read, and the old copy stays.
- A copy holds at most 5,000 people. Of a longer directory, the first ones
  are kept and a warning is logged.
- A copy counts for 24 hours after it was read. A refused read (401, 404)
  and trust or federation that ended here drop it; the search checks both
  for every query, and the read before every page. No event announces
  changes, because the hourly read covers them.

**Searching.** Listed people come after the people already known, by a part
of their name or username, or by exact handle when their instance does not
let them be looked up. They fill the places that the known ones leave.

Being listed or found creates no contact, no grant, and no request. Whoever
is found gets a row in `federated_principals`, because sharing needs a
`target_ref`. Their profile is read only once something is shared with
them.

### 13.2 Packages from trusted instances

A publisher can offer an app to the instances that theirs trusts. A person
there finds it in their Store and gets a copy of their own, with their own
data. Nothing of it runs on the publisher's instance, and nothing is shared
live. Below, A offers and K gets.

**Offering.** The publisher of an instance package switches the offer on, per
package (`package_offers`). It is off by default.

- It needs a release that everyone on A can see (409
  `not_visible_to_everyone`) and the publisher's own decision, like getting an
  app: an agent needs a turn that carries it (403 `consent_required`). Ending
  the offer needs neither. While federation is not active, nothing can be
  offered (409 `federation_inactive`).
- The offer holds the releases that everyone on A can see, that were not
  withdrawn, and whose publisher's account is active. This is decided for
  every request, so what hides a release on A hides it from the next request
  of K.
- Whatever takes away the last such release ends the offer itself, in the same
  transaction and under the package fence. Showing the app to everyone again
  does not offer it again.
- Only packages that were published on A can be offered. Bundled apps, apps
  from Cognis Store and apps from another instance answer 404, like everything
  that the caller did not publish.
- Offering fixes the publisher's username (section 4.1), because the listing
  names it.

**Serving.** K asks as an instance (`sub = instance`), so A learns that K asked,
and never for whom.

| Route under `/federation/v1/packages` | Answer |
|---|---|
| `GET /` | `{format: 1, packages: [package, ...]}` |
| `GET /{package_id}/{version}/archive` | The archive of an offered release |
| `GET /{package_id}/{version}/media/{name}` | A picture of it, by its name in the listing |

- A `package` has the shape of a package in the Cognis Store index
  ([apps-store.md](apps-store.md), C1), with its ID on A, plus
  `offered_by: {handle, name}`. Size and SHA-256 are listed for the archive and
  for every picture. Capabilities are not listed, because K derives them.
- The names of pictures are made from their digests, because file names in an
  archive may be anything.
- An instance that A does not trust gets the empty listing and 404 for every
  file: the answers of an instance where nobody offers anything. Trust is
  decided before any package is looked up, so existing and unknown packages do
  not differ in work either. The rule for trust is that of section 13.1, on
  both sides, and there is no further setting.
- At most 200 packages with their 5 newest versions and 4 MiB, the newest
  packages first. A longer offer is cut, and a warning is logged.

**Trust in the content.** The request is signed by K and answered by the origin
over TLS, like everything else between instances. So the listing needs no
signature of its own and no rollback floor, unlike the index of Cognis Store,
which a content network distributes. K checks the bytes of every file against
the listing before it opens them.

**Copies on K.** The Store of K reads copies (`federation_package_catalogs`), so
it never waits for another instance.

- The leased loop `federation-packages` asks every trusted instance each hour.
  In addition, whoever opens the Store causes a question in the background when
  a copy is older than 5 minutes, or 1 minute when the instance did not answer.
  The catalog says which instance is being asked (`asking`), and the page looks
  again.
- Of overlapping questions, the outcome of the latest one counts, whether it is an
  answer or silence.
- An instance that does not answer, or answers with something that is no
  listing, keeps its copy. The Store shows it, says which instance is silent,
  and offers nothing of it to get. After 7 days without an answer the copy is
  dropped. 401 and 404 mean that there is no offer.
- The end of trust or of federation on K ends the use of a copy at once; the
  loop deletes it.
- A copy is keyed by an entry of the trust list, so other instances cannot add
  rows.
- Every package is checked and cleaned by itself before it is kept, and one that
  breaks a rule is left out. The ID must be one that a person can publish
  (`local.<name>.<app>`), the publisher's handle must be on the origin, and a
  version number has at most 32 characters.
  Names, taglines, captions and other single lines are cleaned like every other
  remote text. Descriptions are shown like those of Cognis Store: they load
  nothing.

**Identity.** Package IDs are unique only within an instance. K stores a package
of A under `fed.<hash>`: the first 160 bits of the SHA-256 of the origin and the
ID on A, in base 32. The publisher `fed` is reserved; neither Cognis Store nor a
person on K can publish under it, and K refuses it in every other archive. The
same package of the same origin always has the same ID, and nothing of A can take
over or update a package of K, of Cognis Store, or of another instance.

The archive names itself by its ID on A. After the check of its digest, K writes it
again with the ID on K in place of the one on A: in the manifest (`id`,
`publisher`), and wherever the ID or the label namespace made from it
(`local__alice__notes`) stands on its own in a text file, also inside its skills.
So everything that K keeps by package ID stays apart: skills
(`pkg.<id>.<skill>`), file labels, setups and releases. The result is packed
deterministically, and only this result is validated, stored and used.

- `package_versions.release_digest` is the SHA-256 of what K stores. A person's
  choice is bound to it, and every cold read is verified against it.
- `package_versions.remote_source` records the origin, the ID and the archive
  digest there, and the publisher's name and handle at that time. A release that
  is offered again with other bytes under the same version is refused
  (409 `store_mismatch`).
- An archive with another ID, version, name or kind than the listing says is
  refused in the same way.

**Getting it.** From here the rules of Cognis Store apply unchanged
([apps-store.md](apps-store.md), C3 and C4): who may install for whom, the
person's own consent, the limits of an archive, and updates that wait for an OK
when the app can do more.

- Before an install, an update or the OK for one, K asks A again. 409
  `instance_unavailable`: A does not answer. 409 `not_offered`: A does not offer
  the version (any more), or K does not trust A (any more). Authorization and
  consent come first, so a refused caller causes no request.
- What the app can do is shown before, on its page. For that, K downloads the
  archive, adapts and validates it in memory, and stores nothing. It keeps only
  the result, for the last 128 releases. It reads one archive per instance at a
  time.
- K's validator decides. A release that it refuses is shown as not usable here.
- K stores an archive only for somebody who may install it, and only while somebody
  uses it. The leased loop `package-remote-releases` deletes the archive of a release
  that no app, setup, or open plan uses and that nobody asked for since a day, also
  while federation is off. Its row stays, so the version keeps meaning the same
  archive, and whoever gets it later causes a new download. A failed delete is tried
  again. Whoever has the app already, or would move to no newer version, causes no
  download.
- One instance can add at most 50 releases to K in a day, whoever asks for them (409
  `import_limit`). An agent may stage updates without anybody looking, and each
  leaves the skills of its release behind, also when nobody accepts it. An archive has
  at most 20 MiB packed and 20 MiB unpacked, so the number bounds what is kept. It
  counts every release that somebody asked for in the last day, also one that was
  here already. The limit is approximate: releases that are recorded at the same
  moment do not see each other.
- The page and the card name the publisher with their handle, and say that Cognis
  Store has not reviewed the app. Cognis never features such an app.
- Pictures come through K, with the checks and limits of Cognis Store pictures. A
  controller keeps up to 16 MiB of them in memory.

**When A goes away.** Whoever has the app keeps it and can use, set up and remove
it, whether A is unreachable, not trusted any more, blocked, or federation is
off. There are no updates then. Nobody else can get it, although K has the
archive. It is listed under *Yours*, not in the section of other instances.

**Agents** use the package tools: `package_publish` with `offer_to_instances`,
`package_list` (`instances`, `instance_packages`, `offered_to_instances`),
`package_get` (`inspected`: what the newest usable version can do),
`package_install`, `package_update`, and `package_uninstall`.

## 14. Security and operations

### 14.1 Invariants

1. Nothing a remote instance sends grants local authority. Authority
   comes only from `federation_grants` created by local owners and from
   the recipient's own acceptance.
2. A remote principal never authenticates to local session APIs and is
   never a `users` row. No federation path requires a `users` row for a
   remote principal. A login through the home instance (section 16.2)
   signs in to a local account whose owner linked it, as that account.
3. Key lookup is scoped to the token's issuer, and the subject's host
   must equal the issuer's host.
4. The owning instance evaluates every access live; the recipient side
   caches no content. A package (section 13.2) is not shared but copied: the
   release belongs to the recipient's instance from then on.
5. No remote content runs with the recipient instance's origin
   privileges: Rich definitions are re-validated and their references
   rewritten, proxied bytes use the private response policy, avatars are
   re-encoded, and text is escaped.
6. Remote content that reaches an agent is untrusted and passes the
   tool-result trust boundary.
7. Outbound calls reach only public addresses (or explicitly allowed
   private ones), never follow redirects, and never fetch URLs taken
   from payloads. Unverified tokens cannot trigger unbounded fetches.
8. Turns serving remote parties never read or write the owner's
   personal memories on behalf of the remote party, except the core
   memories a channel deliberately carries (section 9); they run with a
   hard tool boundary that fails closed and normal Intaris evaluation.
9. Logs and metrics are content-free: instance, principal ID, grant ID,
   operation, status, and latency. Never the `Authorization` header,
   message text, or document content, and no handles in metric labels.
10. A short handle is shown only for the one person whom its domain named
    in the last 24 hours and who claims it, and always with the instance.
11. Another instance can say who signs in here only for an account whose
    owner linked that identity after confirming the password, and only
    while an administrator lists the instance as trusted. It replaces the
    password, nothing else.
12. A credential for an external agent goes only to the origin of the card
    that a person confirmed it for, and client credentials only to the token
    endpoint that they confirmed. What a card asks for beyond that waits for
    the person.
13. An access key opens one agent and nothing else. Its secret exists in the
    answer that shows it to the owner and in the program that got it. Everything
    that can be wrong with it gets the same answer.
14. A package of another instance is stored, named and updated only under the
    ID derived from its origin. Its bytes are checked against the listing
    before they are opened, and nothing of it runs or is stored before
    somebody with the right to decide it gets it.
13. Nobody on another instance starts an action, an upload, or a chat in the
    name of a disabled account.
14. An instance that has no federation key and never worked with another one
    runs no background loop for federation. One that did, and lost its key,
    runs only those that end what it accepted before: the turns and questions
    of A2A tasks, sign-in codes, and releases of other instances that nobody
    uses. `has_federated` in `cognis/core/federation/instances.py` decides it
    once, when the controller starts.

### 14.2 Accepted risks

- An instance admin can impersonate their own users toward other
  instances. This is inherent to federation (email, Matrix, and Mastodon
  share it); trust decisions are per instance.
- Content a recipient, or the recipient's agent, has read cannot be
  recalled.
- A longer text that an agent writes before it calls a tool is visible to the
  remote person until the tool call takes it back (section 11.3), as it is to a
  person here who uses a shared agent. Whoever looked at that moment has read
  it, and an instance that does not follow the rules can keep it. Only the
  first 240 characters of each response are certain to stay on A. So what an
  agent may know is decided by its profile, its executor and its instructions,
  not by the hold.
- An owner sees when a person has a document open, because K holds a
  stream for it, and an instance sees that of the people on the other one
  who use its documents. People on one instance do not see it of each
  other. A shows it to nobody: it has a gauge of all streams
  (`cognis_federation_document_streams`) and no list.
- The same holds for an open project: its owner can see that a person elsewhere has it
  open, and nobody else can. A shows it to nobody.
- A chat of a person elsewhere with a project agent is stored on A, on the account of the
  agent's owner, who can read it also when it is private (section 12.3).
- A member elsewhere can ask a project agent for whatever the project's skills and
  knowledge bases and its instructions say, and at the expense of the agent's owner, as
  a member here can.
- A document sent in a chat stays shared when the chat ends, as for people
  on the same instance. If the chat ends while K stores what it just read, K
  can show the document without the chat.
- When the owner's account is deleted, their chats are gone on A, and A
  answers as for a chat that never existed. K then shows the chat as not
  available until the person removes it from their list.
- A compromised certificate authority or DNS can serve false keys. That
  is the same trust root as the rest of the web.
- A domain that takes a short handle back is noticed when the person is
  searched for, or after 24 hours at the latest. Until then other people
  here see the old name next to the right instance.
- The owner of a domain with short handles sees when an instance asks about
  one, as the person's instance sees reads of the profile.
- A trusted instance can keep the names and bios of listed people for as
  long as it wants, whatever it shows. That is why only trusted instances
  get them, and only of people who chose it.
- A trusted instance can sign in to the accounts here that are linked to
  its people (section 16.2). The second factor of the account stops it,
  if there is one.
- Whether at least one instance is trusted is public, because the sign-in
  page offers the login only then.
- Ending trust, blocking and `off` stop the next login through the home
  instance. Sessions that exist by then stay, as after any other change of
  how people sign in. Unlinking and disabling the account end them.
- Changing the password keeps the link, as it keeps the second factor.
  Whoever takes an account back has to look at its home identity too.
- Many strangers together, from different networks, can make A ask an
  instance that it trusts as often as that instance accepts it, and so
  hold up logins from there. One is enough where that instance accepts no
  more per minute than the 20 that each controller of A lets one network
  bring back; the default is 600. Other requests are not affected (section
  6.6).
- The fetch of keys for a login counts against the public limit per client
  address of the instance that serves them, like every other fetch. It
  happens about once an hour in each controller.
- A trusted instance can keep an app that it got, and pass its source on.
  Withdrawing a release stops only the next download.
- An app from another instance runs its programs with the rights that people
  here give it, as an app from Cognis Store does, and nobody reviewed it. The
  Store says so before anybody gets it.
- An offering instance sees when this one reads a listing, a picture or an
  archive. From an archive that is read for its page it can tell that
  somebody here looked at the app, but not who.
- Installing or staging a release creates its skills, and skill versions are kept, as
  for Cognis Store releases. So a trusted instance that keeps publishing and an agent
  here that keeps updating can add up to the daily limit of section 13.2, day after
  day. Ending the trust ends it.
- What people and agents here send to an external agent leaves Cognis, and
  nobody vouches for who runs it. Its page says so before it is added.
- Whoever has an access key is its program. The owner sees when it was used
  last, not from where.
- The origin of an access key is what its owner says. Nothing proves that the program
  runs there, so for keys the allow list and the block list hold owners who tell the
  truth. Only `federation.mode` `off` ends all keys. Pushes go to that origin alone, so
  they reach nobody else.
- An external agent that never says how a message ended leaves that open for the
  person (section 11.5). The alternative, sending it again, can do the work
  twice. An agent that asks something else and then exactly the first question
  again, with the same message ID and time, gets the first answer again.
- When a controller crashes between writing an answer without a task and noting
  it, and no controller runs for the next 7 days, the files inside that answer
  are cleaned up, and the answer names files that do not open.
- One controller stops the work for ended access (section 11.3). When it crashes,
  another one takes over after up to 30 seconds. No request and no new turn is
  accepted meanwhile, and streams end by themselves.
- Several replicas count wrong keys separately, so somebody who guesses has that
  many times the tries. With 256 random bits this changes nothing.
- A stranger who knows the ID of a key can lock its program out by sending ten
  wrong keys a minute with that ID. The ID is part of the secret and of nothing
  that the program shows.
- Somebody who revokes the grant of a credential to an agent does not change an
  external agent that was added with it: it belongs to the person. Removing it or
  revoking the credential does.
- A program that builds its package ID or a file label from pieces keeps the
  one of the other instance, since only written ones are adapted. Its files then
  have a label that the app itself may not show.

### 14.3 Data ownership

| Data | Owner |
|---|---|
| Shared resources, grants, transcripts of turns serving remote parties | Owning instance (Cognis DB, Intaris) |
| Inbound items, the principals cache, blocks, transcripts of a person's chats with remote agents | Recipient instance |
| Federation policy | Each instance's settings table |

The Intaris and Mnemory data rules in `AGENTS.md` apply unchanged:
federation adds metadata tables and columns only.

### 14.4 Schema

New tables, each with an Alembic migration and an idempotent bootstrap
path, tested on SQLite and PostgreSQL:

- `federation_instances`: observed state (origin, keys, key fetch time,
  versions, last contact, last error, dropped pending items); created
  only after a verified
  signature or a successful outbound call. One owner of a wildcard
  domain can prove any number of instances, so the table is capped at
  10,000 rows, and rows without related records are removed 30 days
  after the last contact. At the cap, a new instance without a related
  record is served from the process cache only;
- `federation_inbound_sync`, `federated_principals`, `federation_grants`,
  `federation_inbound_items`, `federation_user_blocks`,
  `federation_outbox`, `a2a_tasks`, `a2a_remote_tasks`;
- `federation_project_marks`: `item_id`, `remote_id` (a chat or document of A), `read_at`,
  `starred`, `title` (only while starred), `custom_views_allowed` (section 12.4);
- `federation_directory_entries`: `instance_id`, `username`,
  `display_name`, `bio` (section 13.1);
- `package_offers`: `package_id`, `offered_by`, `offered_at`, and
  `federation_package_catalogs`: `origin`, `packages`, `digest`, `read_at`,
  `failed_at` (section 13.2);
- `external_agents` (section 11.5), `agent_access_keys` and `a2a_pushes`
  (section 11.6);
- `retired_usernames`: the fixed usernames of deleted accounts and when
  they were retired (section 4.1). Nothing links them to the account;
- `federation_home_links`: `user_email` (one identity per account),
  `instance_id` and `username` (unique together: one account per
  identity), `linked_at` (section 16.2);
- `federation_login_codes`: the SHA-256 of a sign-in code, the person, the
  `auth_version` of the account, the instance that may use the code, its
  PKCE challenge and nonce, and when it expires (section 16.2).

New columns:

- `users`: `username` (unique), `username_locked_at`, `bio`,
  `federation_discoverable`, `profile_version`, `federation_listed`,
  `short_handle` (not unique: it is a claim);
- `federation_instances`: `directory_read_at`;
- `mfa_challenges`: `home_origin`, the instance whose word replaced the
  password (section 16.2);
- `agents`: `federation_step_profile_id`, `federation_returns_documents`;
- `project_agents`: `shared_with_remote_members`, the consent of the agent's owner,
  `a2a_tasks`: `project_id`, and `conversations`: `project_choice` and
  `project_choice_shared`, the last choice about a project chat (section 12.3);
- `a2a_tasks`: `takes_questions`, `question_id`, and `a2a_remote_tasks`:
  `question_id` (sections 11.3 and 11.4);
- `a2a_tasks`: `access_key_id`, and `a2a_remote_tasks`: `external_agent_id`,
  `may_have_arrived_at`, `answered_question_id`. `principal_id` and `item_id` can be null, and a
  constraint says that exactly one of the two references is set;
- `federation_inbound_items`: `remote_agent_id`; `starred` and
  `custom_views_allowed` (section 10.2);
- managed channel binding: `federation_version`,
  `federation_notified_version`, `federation_ended_at`;
- `package_versions`: `remote_source`;
- `app_channel_deliveries`: `recipient_principal_id`, with
  `recipient_email` made nullable and a constraint that exactly one of
  them is set.

Policy lives in settings (section 5.1). `federation_instances` caches
observed state and never decides trust.

## 15. Phase 1 implementation plan

| WS | Scope | Depends on |
|---|---|---|
| 1. Usernames and profiles | `users` columns, migration and backfill, profile API and UI, usernames shown wherever people are picked | — |
| 2. Federation core | Settings and status, key set, discovery, routes and middleware, token signer and verifier, outbound transport, `federation_instances`, outbox and worker, events and resource metadata endpoints, `manage_federation`, admin UI, health | 1 |
| 3. Shared core of both sides | `federated_principals`, profile lookup and avatars, people search in `search_channel_targets` and `find_project_share_recipients`, `federation_grants` with the grant service and access predicate, inbound items, acceptance and decline, blocks, inbox kinds, agent tools, "From other instances" UI | 2 |
| 4. Documents and apps | Document eligibility and sharing, the federated `Actor`, the document federation API, the recipient rendering path, actions and comments, `fed_` references | 3 |
| 5. Federated managed channels | `app_like_channel`, the `federated` channel type and publication path, the channel federation API and DTO, the recipient-side contact conversation and signals | 3, 4 (shared documents) |
| 6. A2A | Agent grants, `system:federation` and federation profiles, Agent Cards, server mapping, `a2a_tasks` and settlement, client with `a2a_remote_tasks`, remote agents as chat and managed-conversation targets | 3 (4 for artifacts) |
| 7. Project participation | Project grants with the local roles, shared chats and tasks, project agents, one event stream, remote project in the normal project page | 4, 6, 9 |
| 8. Two-instance qualification | A compose stack with two controllers, a local CA, and `COGNIS_FEDERATION_PRIVATE_DESTINATIONS`; end-to-end scenarios for every use case; grows with each workstream | 2 |
| 16. Executor rules | `execution.executor_rules` by audience, one resolver for every reader of the binding, agent tools, agent editor | 6 (audience `federated`), 5 (remote people as `contacts`) |

Workstreams 4 and 6 can run in parallel after 3.

Phase 1 acceptance, in the two-instance stack:

- Each use case works end to end from the recipient's own UI: a managed
  channel to a remote person, a document and a live app with comments
  and actions, a chat with a remote agent, agent-to-agent through a
  managed conversation, and project participation.
- Every event names its recipient, and every resource has readable
  metadata after a revoke or decline.
- Unshare, decline, user block, instance block, `allowlist` mode, and
  `off` mode each stop access on the next request, and re-enabling
  restores what was not revoked.
- Verifier negative tests: another instance's key with a forged `iss`, a
  `sub` whose host differs from `iss`, a wrong `aud`, an altered method,
  path, or body, an expired or over-long token, and the fetch budget for
  unknown `kid`s and unverified issuers.
- The outbound transport refuses private, CGNAT, link-local,
  IPv4-mapped private, and redirect targets, and accepts allowed private
  destinations.
- A revoke racing an undelivered create leaves nothing visible on the
  recipient side.
- A2A turns see the agent's own memories and their per-person memory,
  never the owner's personal memories, and write only into the
  per-person scope; they fail closed without a federation profile; a
  repeated `SendMessage` after a client crash creates no second turn.
- The Mnemory contract tests cover the federated memory subject the same
  way they cover local grantees, and no Mnemory request from an A2A turn
  has the owner as `sub`.
- A federated reader who may comment takes part in the `internal` threads of
  what was shared (section 10.4), and never lists those of public links,
  deliveries, or submissions.
- An A2A turn without the owner's deliverable permission has no
  `write_deliverable` or `attach_artifact`.
- Killing a replica in the middle of an A2A task leaves exactly one
  settled task on A and exactly one appended result on K.
- An HA deployment with external crypto and no federation key starts and
  reports `federation_key_missing`. Upgrading such a deployment never
  activates federation, although `federation.mode` defaults to `open`:
  discovery and every federation and A2A route return 404, no outbound
  federation request is made, and no worker sends anything until an
  operator provides a key.
- Remote HTML, SVG, and custom blocks never run with the recipient
  instance's origin, and the recipient's browser never contacts the
  owning instance.

## 16. Phases 2 and 3

Phase 1 rules (sections 4 to 14) apply unchanged. Each item below ships
behind the same effective state (section 5.1): when federation is not
active, none of its routes, workers, or UI entry points work.

### 16.1 Phase 2: live collaboration and open A2A

**Live documents and document chat: built.** Section 10 has the contract,
and 10.4 compares it with sharing on one instance. The chat has no
capability of its own: whoever may run the actions of a document may use
its chat, on every instance.

**A2A streaming and questions: built.** Sections 11.3 and 11.4 have the
contract. A stream also carries the text of the answer while it is written,
which this section first left out.

**A2A with agents outside Cognis: built.** Section 11.5 has the contract for
agents that people here add, and section 11.6 that for access keys and push
notifications.

**Key rotation.** `manage_federation` gains `rotate_key` for generated
keys: publish, switch `active_kid` after the cache lifetime, then retire,
driven by a leased loop. Externally provided keys stay manual, and
status reports the next step. Section 6.2 has the rules.

**Replay store: not built yet.** No endpoint needs one: each is
idempotent by its own key, monotonic (section 6.5), or deduplicated by
`messageId` (section 11.3). The first endpoint that creates work without
such an identity brings the store with it: `jti` values recorded until
token expiry. Until then, a new endpoint must be idempotent by its own
key.

### 16.2 Phase 3: identity and discovery across instances

**Login through the home instance.** For full-trust *local accounts*
only. Karel has an account on A and one on K, his home. He links the first
to `@karel@k.example` once, and from then on signs in to A with K instead
of his password on A. K acts as a minimal OpenID Connect provider for
instances it federates with.

*Who may vouch.* A accepts a login only from an instance in
`federation.trusted_instances`, in every mode, because that instance can
then sign in as the linked person. K lets its people sign in to every
instance that federation is active toward (section 5.1), after consent.
There is no further setting.

*What it replaces.* The password on A, nothing else. If the account has a
second factor, or A requires one, A asks for it as after a password. What
K says about how the person signed in there is neither sent nor trusted. A
login never creates an account, never matches by email or username, and
never changes a role. A disabled account cannot sign in, whatever K says.
All other ways to sign in stay.

*Linking.*

- Karel links his home identity in his profile settings on A. He enters his
  handle on K, his password on A, and a second-factor code if the account
  uses one. The same flow with K then proves that the handle is his.
- An account has at most one home identity, and a home identity at most one
  account on A. The database enforces both.
- An administrator sees the home identity of an account and can unlink it,
  but cannot link one. An API key can neither link nor unlink.
- Unlinking needs no contact with K and works while federation is inactive.
  It ends every session of the account, as a new password does, because
  whoever came in through K has to leave too. This also ends the logins and
  the linking that are under way (`auth_version`).

*The flow.* The browser moves between the instances; A and K contact each
other only once, for the code.

| Step | Route | What happens |
|---|---|---|
| 1 | A: `POST /api/auth/home-login/start`, or `/link` for a signed-in account | A returns the address on K and seals the attempt into a cookie |
| 2 | K: `GET /api/auth/home-login/authorize` | K takes the request out of the address into a cookie and opens `/home-login` |
| 3 | K: `GET` and `POST /api/auth/home-login/request` | The page names A and the handle that A gets to know. Karel agrees or refuses. If he is not signed in on K, he does that first |
| 4 | A: `GET /api/auth/home-login/callback` | A takes the code out of the address into the cookie and opens its own page |
| 5 | A: `POST /api/auth/home-login/finish`, or `/link/finish` | A redeems the code, and signs Karel in or links the identity |
| 6 | K: `POST /federation/v1/login/token` | K answers A, in step 5, with the ID token and nothing else |

- The routes that the browser opens are below `/api/`, because the service
  worker of the web app answers other paths itself.
- The authorization request has these fields: `response_type=code`,
  `scope=openid`, `client_id` (the origin of A), `redirect_uri` (that
  origin plus the callback path), `state`, `nonce`, `code_challenge`, and
  `code_challenge_method=S256`. Another value, a missing field and a
  repeated one are refused without an answer to A. Unknown fields are
  ignored, as OAuth wants it, so a later version can add some. K sends the
  browser only to the callback path on the origin of A, so there is no
  address to choose.
- Before K asks Karel, it checks that federation is active toward A and
  that a Cognis instance answers there (its discovery document, section
  6.1). Only signed-in people can cause that request.
- The authorization response is `code`, or `error=access_denied`, with
  `state` and `iss`, the origin of K (RFC 9207).
- K names A and asks for consent on every sign-in, and remembers nothing
  about it. The answer names the question, the account and the handle that
  the page showed, and K refuses it when one of them changed meanwhile, for
  example in another window. The page refuses to work inside a frame.
- Agreeing fixes Karel's username on K, like every other use of it with
  another instance (section 4.1).

*Codes and tokens.*

- A code has 256 random bits, lives 60 seconds, and is stored as a hash.
  The first exchange deletes it, whatever comes of that, and one that
  nobody uses is deleted within an hour. K gives an ID
  token for it only to the instance that asked, with the right
  `redirect_uri` and PKCE verifier, for an account that is active and
  was not signed out everywhere since. Every refusal is the same
  `invalid_grant`. So no replay store is needed (section 16.1).
- A proves itself with `private_key_jwt`: a token with `typ`
  `cognis-login-client+jwt`, `iss` and `sub` its origin, and `aud` the
  origin of K. Without a valid one the code is not touched, and the answer
  is the 401 of section 6.3.
- The ID token has `typ` `cognis-login-id+jwt`, `iss` the origin of K,
  `aud` the origin of A, `sub` the handle, and `nonce`. There is no access
  token, no user info endpoint and no other scope or claim. A refuses a
  handle on another host than `iss`.
- Both are signed and verified like request tokens (section 6.3): the same
  key set, lifetime, clock skew and limits for fetching keys. The `typ` of
  each is required, so none of the three can stand in for another.

*What keeps an attempt with its browser and person.*

- What a browser needs for the next step is in a cookie that only the
  instance can read and that no page can: encrypted with a key derived
  from the secrets key, `__Host-`, `Secure`, `HttpOnly`, and
  `SameSite=Lax`. It has `state`, `nonce`, the PKCE verifier, the instance
  that was asked, and for linking the account with its `auth_version`. Any
  controller of the instance can go on with it. Nothing is stored for
  strangers. It lasts 10 minutes, and 2 minutes once the code is in it.
- A refuses an answer whose `state` or `iss` is not that of the attempt in
  this browser, and lets the attempt go on. The PKCE verifier makes a code
  from another attempt worthless.
- Who typed a handle gets that person or nobody. An attempt to link cannot
  sign in, an attempt to sign in cannot link, and only the account that
  began the linking can finish it.
- The requests that change something need the `Origin` of the instance's
  own pages, so another website cannot start, finish, or agree.
- Codes, `state` and tokens are in no address that a page, a referrer or
  the browser history keeps: the routes that receive them answer with a
  redirect, `Cache-Control: no-store`, and `Referrer-Policy: no-referrer`.

*Ending it.* A reads the settings, the link and the account again when the
browser comes back, in the transaction that signs in or links. A question
for the second factor remembers the instance that vouched and ends with its
trust. It has a purpose of its own (`home_login_verify`,
`home_login_setup`), so that an older controller, which would not check the
trust, refuses it during an upgrade. The last check holds the account and
the federation settings until the commit. So unlinking, blocking, ending
trust and `off` also stop what is under way: once an administrator has the
answer that an instance is blocked, nobody comes in through it any more. K
does the same when it gives out a code and when it exchanges one.

*What strangers learn.*

- The sign-in page offers the login only while federation is active and at
  least one instance is trusted. It asks for a handle or a host and shows
  no list. `GET /api/health` tells the page where it can offer it
  (`federation.home_login_origin`).
- Step 1 sends the browser to any address that was typed and says nothing
  about trust. A does not contact it.
- In step 5, every failure has the same answer, 8 seconds after it began: an
  instance that is unknown, not trusted, blocked, or not reachable, a wrong
  code, an identity that is not linked, and a disabled account. A contacts
  only trusted instances, at most 20 times a minute per client network.
- The public metrics tell no more than that a login failed, and only after
  those 8 seconds. The exchange, the keys that A and K fetch for it and a
  refusal by a limit are in none of the counters for requests between
  instances, on A or on K. The logs have them, and A's log has the reason.
  Keys for logins have a cache and fetch limits of their own in each
  controller, so a login does not change what other requests do either.
- Someone who is linking is signed in and proved who they are, so they do
  learn that their instance is not trusted, or that somebody else has the
  identity.

*Where it is offered.* Only where the browser comes back to what it keeps:
in a page of its own at the public base URL. The native apps open other
servers in another browser, so they do not offer it. An installed web app
keeps its own cookies and gets the answer itself, because the callback is
in its scope. If a system opens the answer elsewhere, the login fails there
like any answer to another browser.

**Short handles.** A person can be found by a name on a domain of their own,
confirmed through WebFinger and by their profile. Section 4.4 has the rules.

**Directory sharing.** Instances that trust each other list the people who
chose it in each other's people search. Section 13.1 has the rules.

**Packages from trusted instances.** People offer the apps and skills that
they made to the instances that theirs trusts. This is how both are shared
across instances: a copy is installed, never a live share. Section 13.2 has the
rules.

### 16.3 Workstreams

| WS | Scope | Depends on |
|---|---|---|
| 9. Live documents and chat | Event stream, `chat` capability | 4 |
| 10. A2A streaming and questions | Streaming, `INPUT_REQUIRED` | 6 |
| 11. External A2A agents | Outbound agents, inbound access keys, push | 10 |
| 12. Key rotation | `rotate_key`, its loop and status. The `jti` store comes with its first user | 2 |
| 13. Login through the home instance | OpenID Connect provider and relying side, account linking | 3, 12 |
| 14. Short handles and directory | WebFinger, alias confirmation, trusted directory | 3 |
| 15. Packages from trusted instances | Offer, listing, copies, adapted releases, Store section and publisher switch | 3 |

Phase 2 is workstreams 9 to 12; Phase 3 is 13 to 15. Workstream 8
(two-instance qualification) grows with each of them, and a phase is
complete only when its scenarios and negative tests pass there, on
PostgreSQL and with two controller replicas on the owning instance.

## 17. Related decision: sharing an agent on the grantee's executor

Sharing an agent with `grantee_executor` scope stays supported locally
but is not the recommended way to share an agent. Tools, MCP servers,
secrets, and credentials belong to whoever provides the executor, so on
the grantee's executor none of the owner's configuration travels with
the agent. On the owner's executor the agent works with everything the
owner configured, including the credentials its tools need. The share
UI should default to the owner's executor. Across instances this mode is
not offered; the equivalent is A2A between each side's own agents.
