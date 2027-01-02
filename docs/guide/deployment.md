# Deployment

## Unified companion inference

Intaris and Mnemory can use Cognis's OpenAI-compatible `/v1` endpoint instead of
separately configured upstream keys. The [Inference API guide](inference-api.md)
describes global admin routing, service JWT mounts, rotation, startup ordering,
metrics and embedding migration. The [local Compose stack](local-compose.md)
wires the endpoint and isolated credentials automatically. Use compatible
companion releases; older direct-provider installations remain supported.

Cognis is designed as a cloud-native controller with one or more executors. The controller can run in a stable server environment while executors run wherever tools, browsers, credentials, files, or network access should live.

## Deployment model

S3 tool-output retention uses a temporary disk-backed metadata inventory with
a 1 MiB SQLite page cache rather than retaining the whole bucket listing in
Python memory. Provide writable temporary storage (`TMPDIR`, or the system
default) with enough disk space for keys, timestamps, sizes and their index.
Do not use a memory-backed temporary volume when reducing container memory is
the goal. Incomplete inventories never initiate deletion; failed maintenance
is retried by the normal maintenance loop. Temporary files are removed on
normal completion, errors and cooperative cancellation. Abrupt process death
can leave scratch directories until the container's temporary storage is recycled.

Rich data evaluation also writes to temporary storage. Each controller process
keeps two DuckDB worker subprocesses, each capped at 2 GiB of address space,
with a 512 MB buffer budget and up to 512 MiB of spill files per job, plus the
Rich temporary directories and kept evaluation catalogs. On Kubernetes, mount a
disk-backed `emptyDir` with a `sizeLimit` on `/tmp` (and on `COGNIS_DATA_DIR`
when it points there) and set `ephemeral-storage` requests and limits, so this
scratch cannot fill the node's writable layer.

In HA, `COGNIS_PROCESS_ROLE=worker` replicas take the lease-owned background
loops (media jobs, knowledge base indexing, storage and lifecycle maintenance),
Rich data evaluation and PDF and image rendering off the API replicas
(`COGNIS_PROCESS_ROLE=api`), which then run no DuckDB or render child process.
Size worker pods for the evaluation pool, ffmpeg, extraction and scratch disk,
and API pods for requests and turns. Run at least two workers so a rolling
update never leaves document data without one. See
[High availability](high-availability.md#process-roles).

Each PostgreSQL-backed controller process keeps `COGNIS_DB_POOL_SIZE`
connections open (default 15) and opens up to `COGNIS_DB_MAX_OVERFLOW` more for a
burst (default 0), closing those when they are returned. HA controllers also hold
two cluster-signal connections each. Budget the sum over every replica, plus the
migration jobs, against the server's `max_connections`, especially on a shared
PostgreSQL: for example two API replicas at 6 + 8 and one worker at 4 + 5 peak at
41 connections and idle at 22.

For opt-in, bounded controller CPU and memory attribution, see the repository
guide `docs/development/controller-allocation-pressure.md`.
`COGNIS_RESOURCE_PROFILING` is disabled by default and independent of the
more expensive allocation-tracing flag `COGNIS_MEMORY_PROFILING`.

The controller owns:

- users, agents, projects, tasks, workflows, schedules, settings, and secrets metadata
- chat and task orchestration
- model routing and provider configuration
- Mnemory and Intaris integration
- the bundled web UI

Executors own runtime work:

- filesystem, shell, search, and LSP tools
- browser automation and persistent browser profiles
- MCP servers attached to the executor
- optional executor-routed LLM inference
- local workspace state and caches

For ephemeral jobs, a WebSocket executor can be mostly stateless. For browser profiles, local identity, code workspaces, and LSP caches, mount a persistent executor home directory.

## Network access of the production images

The published images start, register and run without downloading anything.
Everything they need at runtime is built into the image. Every build checks this
without network access (`docker/check-offline-startup.py`). It starts the
controller application, including database bootstrap, and lets the executor
register with a local stand-in controller. The build fails if Python code in
the process resolves or connects to a remote host, or if any process sends a
request through the standard proxy variables, which the check points at a local
proxy that logs and refuses it. A program that ignores proxy variables is not
detected, but its download fails because the build has no network.

### Controller image

The controller contacts only the services you configure: its database, Redis,
Mnemory, Intaris, Qdrant, S3, LLM and embedding providers, MCP servers,
channels, the identity providers of single sign-on (see *Single sign-on*) and the
Bitwarden or Vaultwarden servers that users connect (see *Vault connections*).
Apart from those, it makes outbound requests only for features whose
purpose is to fetch something, and only when someone uses them:

- `web_search` and `web_fetch`;
- skill import from a URL;
- the Hugging Face model search for local model downloads;
- the result URL an image-generation provider returns;
- Rich map tiles: the tile server in `COGNIS_MAP_TILE_URL`. An empty value
  disables tiles. See the Rich map tiles section below.

The image bundles the web UI, the in-app docs and their media, the tiktoken
encodings, the LiteLLM model cost map, the DuckDB SQLite extension, fonts and
the Chromium that renders Mermaid diagrams. Dependencies that would otherwise
download data are switched off with their own settings. You can override them
with ordinary environment variables:

| Variable | Image default | Effect |
|---|---|---|
| `LITELLM_LOCAL_MODEL_COST_MAP` | `True` | LiteLLM uses its bundled model cost map. `False` fetches the current map from GitHub at startup. |
| `HF_HUB_OFFLINE` | `1` | Hugging Face libraries never contact the Hub. `0` allows it. |
| `TIKTOKEN_CACHE_DIR`, `CUSTOM_TIKTOKEN_CACHE_DIR` | the encodings bundled with LiteLLM | Where tiktoken reads encodings. Encodings missing from this directory fail instead of downloading. |
| `COGNIS_MAP_TILE_URL` | OpenStreetMap | Tile server for Rich maps; an empty value disables tiles. |
| `COGNIS_BUNDLE_DOCS_MEDIA` | `1` (build time) | Bundles the screenshots and diagrams of the in-app docs. `0` leaves them out of a UI build; the docs then show alt text and never load images from another host. |

`cognis-controller` applies the first three defaults itself, so a controller
installed with `pip` or `uv`, or run from a checkout, does not download them
either. Development installs still download packages, and building the image or
the UI downloads its dependencies.

### Executor images

Starting the executor and registering it with the controller does not download
anything in any image variant. Executors install what their configuration asks
for: language servers, OfficeCLI, browsers, MCP server packages and Python
dependencies of skills and programs. Each of these downloads has a setting.
Set it before the executor registers, in the container environment or in
**Settings → Executors**. When a download is off, the feature that needs it
fails with an error that says so; nothing falls back to downloading.

| Download | Setting | minimal | general | development | When off |
|---|---|---|---|---|---|
| Language servers (npm packages, release binaries) | `COGNIS_LSP_AUTO_INSTALL`, executor setting `lsp_auto_install` | off | off | on (servers preinstalled) | A server that is not installed does not start; diagnostics and `lsp` report it unavailable. |
| OfficeCLI binary | `COGNIS_OFFICECLI_AUTO_INSTALL`, executor setting `officecli.auto_install` | off | on (binary preinstalled) | on (binary preinstalled) | Office tools stay unavailable with "auto-install disabled". |
| OfficeCLI self-update | `OFFICECLI_SKIP_UPDATE` | not set | `1` | `1` | Cognis always skips the update check for its own OfficeCLI calls. The image default also covers `officecli` run from `bash`; `0` re-enables it there. |
| Claude Code and Codex | executor setting `harness_runtime.auto_install` | on | on | on | Downloaded only when a provider selects the executor. When off, the provider needs a configured path to an existing installation. |
| Browser binaries | executor setting `browser.auto_install` | off | off (Chrome preinstalled) | off (Chrome preinstalled) | The `chrome` channel never installs. A missing browser fails at launch. |
| MCP server packages started with `npx` or `uvx` | `npm_config_offline=true` or `UV_OFFLINE=1` in the server's `env` setting | not set (`uvx` only) | not set | not set | A package that is not cached fails to start; the server is left out and the executor is marked degraded. |
| Python dependencies of skills and programs (PEP 723) | `UV_OFFLINE=1` | not set | not set | not set | `skill_load` reports the failed preparation; a program fails with `program_environment_unavailable`. Scripts without dependencies and packages already in the uv cache still work. |

A Claude Code or Codex session needs about 150 MB of memory on its executor while it
is open.

Stdio MCP servers do not inherit the executor's environment. They get only
`HOME`, `LOGNAME`, `PATH`, `SHELL`, `TERM`, `USER` and the variables in the
server's own `env` setting, so put the offline switch there. Setting it on the
executor container has no effect on MCP servers.

While a browser session is open, Chrome itself contacts Google services
(component updates, Safe Browsing, account checks). Patchright keeps this
behaviour because a browser without it looks automated. To stop it, add
Chrome's own switches to the executor setting `browser.extra_args`, for example
`--disable-background-networking` and `--disable-component-update`.

An executor installed with `pip` or `uv` outside the image does not set
`LITELLM_LOCAL_MODEL_COST_MAP`, so LiteLLM fetches its cost map when the
executor starts unless you set it. Where `uv` is not on `PATH`, skill and
program environments are built with `pip`, which has no offline mode:
`PIP_NO_INDEX=1` stops index lookups but not requirements that point to a URL.

## Rich map tiles

`COGNIS_MAP_TILE_URL` configures the controller's server-side raster tile URL
template. It defaults to `https://tile.openstreetmap.org/{z}/{x}/{y}.png`;
set it to an empty string to disable tiles. Restart the controller after changing
it. Each replica caches tiles in memory (up to 32 MiB) and makes at most two
upstream requests at once. The configured provider sees requested tile
coordinates and the controller's identifying User-Agent, not reader headers.
Operators using OpenStreetMap must comply with its tile usage policy.

## Knowledgebase vector storage

Knowledgebases are optional. They need `COGNIS_KNOWLEDGEBASE_VECTOR_BACKEND=qdrant`
and an `embedding` model route, and store their vectors in one of two ways:

- **Qdrant server** (default): set `COGNIS_KNOWLEDGEBASE_QDRANT_URL` and, if the
  server requires it, `COGNIS_KNOWLEDGEBASE_QDRANT_API_KEY`. Use this for
  Docker, Kubernetes, HA and any deployment with more than one controller
  process.
- **Embedded**: set `COGNIS_KNOWLEDGEBASE_QDRANT_PATH` to a directory, for
  example `$COGNIS_DATA_DIR/knowledgebase-qdrant`. The controller then runs
  qdrant-client's local mode and no Qdrant server is needed. Search is the same
  hybrid retrieval (dense plus sparse vectors fused with Reciprocal Rank
  Fusion, with the same payload filters). When the path is set, the URL and API
  key are ignored.

Embedded mode is meant for a single-machine install, such as the native
`uv` and Homebrew installs. Its limits:

- One controller process owns the directory, through an exclusive file lock.
  A second process on the same directory, such as another replica on a shared
  volume or a multi-worker server, makes the controller refuse to start with an
  error that names the path. The lock cannot detect replicas that each have
  their own disk; they would silently index into separate stores, so never run
  several replicas with this setting.
- It is not high availability. HA and multi-replica deployments need a Qdrant
  server.
- The store is loaded into memory when the controller starts, and search
  compares against every stored chunk. qdrant-client advises against it above
  about 20,000 chunks; use a server for larger knowledgebases.
- The directory is the only copy of the derived vectors. Back it up with the
  data directory, or reindex the knowledgebase if it is lost.

Switching between server and embedded mode does not move vectors. Reindex the
knowledgebases after a switch.

## Database connections

Each PostgreSQL controller process lazily opens and retains up to 15 database
connections, with no temporary overflow. This preserves the previous maximum of
15 simultaneous connections, but no longer discards connections above five after
each burst. Reuse avoids repeated driver authentication that can block the
controller's event loop. Connection health checks, rollback on return, and
shutdown disposal remain enabled. SQLite keeps up to five connections open and
opens more when a burst needs them.

Budget PostgreSQL capacity for every controller process, overlapping processes
during rollout, other database clients, and reserved administrative connections.
More connections can remain idle between bursts; the per-process maximum has
not increased. Compare `cognis_db_pool_connections_total` and
`cognis_db_pool_connections_closed_total` rates after warm-up with
`cognis_db_pool_checked_out`, event-loop lag, request latency, and workload.
Persistent reconnects or invalidations still require investigation.

## Trusted internal MCP OAuth destinations

OAuth HTTP requests reject private and link-local destinations by default.
An infrastructure administrator can permit an internal HTTPS origin through the
controller environment:

```bash
COGNIS_MCP_OAUTH_TRUSTED_DESTINATIONS='{"oauth-gateway.example.test:443":["10.73.5.19/32"]}'
```

The hostname and address above are fictional; configure your own exact origin
and permitted host address. Restart the controller after a change.
This policy is not an MCP server setting,
tool argument, or OAuth metadata field. It grants network access, not user access.

Keys must be exact lowercase DNS hostnames with explicit ports. Wildcards, URLs,
IP-literal keys, duplicate keys, and empty CIDR lists are invalid.
Values must be canonical RFC1918 IPv4 subnets of `/24` or narrower, or ULA IPv6
subnets of `/120` or narrower. Host routes (`/32` or `/128`) are preferred.
At most 64 origins and 16 CIDRs per origin are permitted.
Invalid configuration fails closed.

Every DNS result for a configured origin must belong to its permitted CIDRs.
A mixed answer that includes an unrelated private or public address is rejected.
The exception does not permit link-local, loopback, multicast, or public networks.
Unconfigured origins retain the default restrictions, including localhost
development support.

Discovery, registration, device authorization, token exchange, and refresh use
the same destination guard. Metadata redirects receive a fresh check per hop.
Credential-bearing requests do not follow redirects.
Each HTTP request connects to a checked numeric IP and retains the original
HTTP Host header, TLS SNI, and certificate hostname validation.
Connection pools are separate for each origin and destination.
OAuth HTTP clients do not use environment proxies or environment CA overrides.
Private certificate authorities must be present in the controller's default
certificate trust store.
This policy does not change executor MCP connections, issuer/resource checks,
or PKCE.

## Trusted internal destinations of controller-hosted MCP servers

An MCP server the controller hosts (`host: controller`) must use HTTPS and
resolve to public addresses only: no loopback (also not `localhost`), private,
shared (`100.64.0.0/10`), link-local, site-local or metadata range, also not
inside an IPv6 form that carries an IPv4 address (NAT64, IPv4-compatible,
6to4, Teredo), checked again on every request. The same rule applies to the
server's OAuth requests (discovery, registration, token and device endpoints).
The controller never follows its redirects; a redirect fails the connection
with `redirect_refused`. An infrastructure administrator can let one exact
origin reach narrow private CIDRs:

```bash
COGNIS_CONTROLLER_MCP_TRUSTED_DESTINATIONS='{"mcp.internal.example.test:443":["10.73.5.20/32"]}'
```

The format and limits are the same as for
`COGNIS_MCP_OAUTH_TRUSTED_DESTINATIONS` above, and the two lists are separate:
an OAuth exception does not admit an MCP server or its OAuth endpoints, and the
OAuth localhost development exception does not apply here.

## Federation

Federation connects independent Cognis instances. Instances prove who they are to
each other and exchange events that say that something changed. An event has no
content. People can look each other up by exact handle, and what arrives from another
instance can be accepted, declined and blocked. Documents and live apps can be shared
with people on other instances
([guide](content-and-sharing.md#share-with-people-on-other-cognis-instances)), and you
can let them send messages to an
[agent](creating-agents.md#people-on-other-cognis-instances). The owner of a project can
add them as viewers or members ([guide](projects.md#people-on-other-cognis-instances)).

### Set it up

Federation needs no switch. An installation whose `COGNIS_PUBLIC_BASE_URL` is a
public HTTPS address creates a signing key at its first start and is then open:
`federation.mode` is `open` by default, so every instance that you have not
blocked may connect. Decide what you want before you start the new version:

1. To keep federation closed, set `federation.mode` to `off` in **Settings →
   Federation**. To allow only instances you know, choose *Trusted only*
   (`allowlist`) and add their addresses to `federation.trusted_instances`.
2. With more than one replica, give all of them the same key set (see
   [Signing keys](#signing-keys)); with `COGNIS_REQUIRE_EXTERNAL_CRYPTO=true` you
   have to provide it.
3. Check **Settings → Federation** or `GET /api/health`: it says whether
   federation is active and, if not, why.

The other instance has to allow yours too. People then share with each other by
handle, such as `@alice@cognis.example.org`.

### When federation is active

Federation is active when all of these are true:

- the setting `federation.mode` is not `off`;
- `COGNIS_PUBLIC_BASE_URL` is `https://host` or `https://host:port`, without a
  path. `localhost` and addresses that are not public count only when
  `COGNIS_FEDERATION_PRIVATE_DESTINATIONS` lists that host;
- the signing key set is available;
- `COGNIS_FEDERATION_CA_FILE`, if set, can be used.

Otherwise every federation route returns 404, and the controller sends nothing to
other instances. **Settings → Federation**, `GET /api/health` and
`manage_federation` report the reason:

| Reason | Meaning |
|---|---|
| `federation_disabled` | `federation.mode` is `off` |
| `no_public_https_origin` | The public base URL cannot be used |
| `federation_key_missing` | There is no key set, for example with external crypto |
| `federation_key_invalid` | The key file exists and cannot be used |
| `federation_ca_invalid` | The CA file is missing or has no certificates |

Changes of the settings apply to the next request on every replica. The other
reasons need a restart after you fix them. See
[Federation](settings.md#federation) for the settings.

### Environment variables

| Variable | Default | Description |
|---|---|---|
| `COGNIS_FEDERATION_KEYS_PATH` | `$COGNIS_DATA_DIR/keys/federation.json` | Private key set that signs requests to other instances |
| `COGNIS_FEDERATION_PRIVATE_DESTINATIONS` | empty | Other instances that may be reached on a private network |
| `COGNIS_FEDERATION_CA_FILE` | empty | PEM file with private certificate authorities for calls to other instances. They are trusted in addition to the public ones |

### Signing keys

The controller creates the key set at startup when the file does not exist. With
`COGNIS_REQUIRE_EXTERNAL_CRYPTO=true` it creates nothing. It starts without the
file, and federation stays unavailable (`federation_key_missing`). To provide a
key set, generate it once, store it as a deployment secret, and mount the same
file in every replica. The command does not overwrite an existing file:

```bash
(umask 077; set -C; python -c 'from cognis.core.federation.keys import FederationKeySet; print(FederationKeySet.generate().to_json().decode())' > federation.json)
```

With the Helm chart, add the file to the Secret in `crypto.existingSecret` and set
`crypto.federationKeysKey` to its key name.

The file is as sensitive as the JWT private key. The controller never replaces a
file that it cannot use. It starts, logs an error, and federation stays
unavailable (`federation_key_invalid`).

Every controller reads the file again whenever it signs a request or publishes its
keys, so a changed file works without a restart. If the file is missing or broken
while a controller runs, that controller logs an error and goes on with the last key
set until its next start.

#### Rotating the key

Ask your management agent to rotate the federation key (`manage_federation` with
`rotate_key`; `preview` shows the plan and changes nothing). No other instance loses
contact, because each one learns the new key before it is used:

1. At once, Cognis publishes a new key next to the old one.
2. After 66 minutes, it signs with the new key. By then every other instance has
   fetched the keys again.
3. About 7 minutes later, it removes the old key. By then no request that was signed
   with it is accepted any more.

The second and the third step need nobody. They also happen when the controller
restarted meanwhile, and late when it was down. The operation `status` shows the key
IDs, which key signs, and the next step with its time. While a rotation runs, another
`rotate_key` changes nothing, and you should not edit the file. The host needs a
correct clock, as federation does anyway. Do not go back to a release without
`rotate_key` during a rotation: it cannot read the file then, and federation stays
unavailable (`federation_key_invalid`) until the newer release runs again. When
`status` shows the stage `idle`, every release with federation can read it.

Several controllers can share the key file that Cognis created. This happens during a
rolling update of the single-replica Helm Deployment, and when you run more than one
controller on the same `COGNIS_DATA_DIR`. They take turns through the file
`.federation.json.lock` in the same directory and see each other's steps with the next
request. They must run as the same user, and the file system must support `flock`
between the hosts, as local disks and NFS version 4 do. Controllers with separate data
directories have separate keys and cannot be one instance. In HA mode Cognis never
changes the file.

#### Rotating a key from deployment secrets

With `COGNIS_REQUIRE_EXTERNAL_CRYPTO=true` Cognis never changes the key set, and
`rotate_key` answers with these steps. The same holds for a file that is a link,
belongs to another user, or is in a read-only directory.

1. Add a new key at the end of `keys`, and leave `active_kid` as it is:

   ```bash
   (umask 077; set -C; python - federation.json > federation-new.json <<'EOF'
   import json, sys
   from cognis.core.federation.keys import FederationKeySet
   key_set = json.load(open(sys.argv[1]))
   key_set["keys"] += json.loads(FederationKeySet.generate().to_json())["keys"]
   print(json.dumps(key_set))
   EOF
   )
   ```

   Put the result into the secret. Make sure that every controller has it. Kubernetes
   updates a mounted Secret within a few minutes, but not one that is mounted with
   `subPath`; there, and with Docker secrets, restart the controllers.
2. When every controller has published the new key for 66 minutes, set `active_kid` to
   its `kid` and update the secret again.
3. When every controller has signed with the new key for 7 minutes, remove the old
   entry from `keys`.

The order matters: `status` takes the last entry for the newest key and tells from
`active_kid` which step comes next. It cannot know when each controller got the file,
so it shows no time.

#### Replacing a leaked key

Do not use `rotate_key` when somebody else may have the private key. It keeps the old
key valid for more than an hour, on purpose. Replace the whole key set instead, also
when a rotation is running. Where Cognis created the file, run this as the user of the
controller, with its environment variables and in its working directory, for example
with `docker exec`. The lock makes sure that no step of a rotation brings the old key
back:

```bash
(umask 077; python - <<'EOF'
import fcntl, os
from cognis.config import load_config
from cognis.core.federation.keys import FederationKeySet
path = load_config().federation_keys_path
new = path.with_name(f".{path.name}.replacement")
key_set = FederationKeySet.generate()
with open(path.with_name(f".{path.name}.lock"), "a") as lock:
    fcntl.flock(lock, fcntl.LOCK_EX)
    with open(new, "xb") as file:
        file.write(key_set.to_json())
        file.flush()
        os.fsync(file.fileno())
    os.replace(new, path)
    os.fsync(os.open(path.parent, os.O_RDONLY))
print(path, key_set.active_kid)
EOF
)
```

It works with the next request, and prints the file and the ID of the new key. It stops
without a change when `.federation.json.replacement` exists there already. With
deployment secrets, put a new key set with one key into the secret and restart every
controller.

In both cases, check with `status` that `key_ids` holds only the new key. Otherwise the
leaked key is still in use. A backup from before has the leaked key too; repeat this
after you restore one.

This is what it breaks:

- Other instances accept the leaked key until their copy of your keys expires, for up
  to about an hour. You cannot shorten that from your side. Until then, whoever has the
  key can act as your instance and as anybody on it. If that matters, ask the
  administrators of the other instances to block yours for an hour.
- Another instance does not know the new key yet. It fetches your keys again when it
  sees the first request, but at most once a minute, and not within 10 minutes after a
  failed attempt. Until then it refuses your requests. Events are sent again by
  themselves; what a person tried in that moment fails and has to be repeated.

Nothing else is lost. Shares, accepted items and handles belong to the address of the
instance, not to the key.

### Network

Other instances call `/.well-known/cognis-federation` and paths below
`/federation/v1/` and `/a2a/v1/`. They have no session. Each request is signed, and the signature
covers the path. A reverse proxy must therefore forward the raw request path
unchanged. For example, nginx changes the path when `proxy_pass` has a URI part,
and also when it has only a `/`. Do not configure a proxy or CDN to cache
`/.well-known/cognis-federation` against its `Cache-Control: private`: other instances
would get old keys, on top of the hour for which they keep a copy themselves.

Anybody can ask `/.well-known/webfinger` which person here an address such as
`acct:alice@cognis.example.org` names. It answers only for people who allow others to
find them, and only with their username and the address of this instance. With
`federation.mode` set to `allowlist` it answers 404 to everything.

Set `COGNIS_TRUSTED_PROXY_CIDRS` correctly (see
**Reverse proxy and TLS**). Before a sender is proven, limits
count per client address. Without this setting all other instances share the
address of the proxy and one limit.

Calls to other instances reach only public addresses. To allow an instance on a
private network, list its host name and network, and restart the controller:

```bash
COGNIS_FEDERATION_PRIVATE_DESTINATIONS='cognis-b.example.test=10.20.0.5/32,cognis-c.example.test=10.20.1.0/24'
```

An entry applies to one exact host on any port. Every address that the host
resolves to must be public or inside its listed networks. Public, link-local, and
cloud metadata networks cannot be listed. Invalid configuration stops startup.

### Shared documents

The owner's instance keeps the only copy of a shared document. When somebody elsewhere
opens it, their instance reads every part of it from the owner's instance, below
`/federation/v1/documents/`, and passes files on in small parts. One picture can have
20 MB, a downloaded file 50 MB and an uploaded one 20 MB.

Every part is a request and counts for the limits per person and per instance
(`federation.principal_requests_per_minute` and
`federation.inbound_requests_per_minute`). A document with a map or many pictures needs
dozens of them. If people report missing pictures or map tiles and
`cognis_federation_rate_limited_total` rises on the owner's instance, raise both
settings there.

While somebody has a shared document or app open, their instance keeps one connection for
it to `/federation/v1/documents/{grant}/events` on the owner's instance. It says when
something changed, and the content is read as before. A reverse proxy in front of the
owner's instance must not buffer these answers (Cognis sends `X-Accel-Buffering: no`) and
must let an answer pause for 20 seconds; Cognis writes at least every 15 seconds and ends
a connection after an hour. If a proxy cuts it earlier, the other instance connects again
after a few seconds, and later after up to 5 minutes. Without the connection everything
works, only later: the document is read when it is opened, after an action, and when the
person returns to its window.

One controller of the owner's instance holds at most 32 of these connections for one
person, 256 for one instance and 1,024 altogether. The gauge
`cognis_federation_document_streams` shows how many there are now. With several
controllers of the reading instance, one of them keeps the connection and tells the
others.

A shared project that somebody has open keeps one more connection of the same kind, to
`/federation/v1/projects/{grant}/events`, for everything in the project. Every 15 seconds it
looks for changes in the database, so there are fewer of them: 16 for one person, 128 for
one instance and 512 altogether on each controller. The gauge is
`cognis_federation_project_streams`. Without the connection the page reads again when the
person returns to its window.

The chat of a shared document runs on the owner's instance with the owner's agent and
model, and so do recordings of a document that somebody listens to. One person can send
12 chat messages in a minute, and a revision gets at most four recordings.

Migration `246_federation_item_choices` adds what a person decides about a shared document
for themselves: the star, and that its custom views may start in Safari and Firefox. Both
start with no. While an older controller of the same installation still runs, nothing
breaks: it does not offer the new requests, and the page then reads as before.

Migration `248_federation_projects` adds what shared projects need. No agent becomes
available to people on other instances by that: in a project of somebody else, its owner has
to allow it first. Add people on other instances to a project only after all controllers
of the installation are updated, because an older one answers their requests with 404.

### Signing in with the home instance

People can [sign in with their home Cognis](security-and-privacy.md#signing-in-with-your-home-cognis)
once you trust that instance. There is nothing else to set up, but:

- It works only at the address in `COGNIS_PUBLIC_BASE_URL`, because the home instance
  sends the browser back there. At any other address of the same server the option is not
  shown.
- The browser opens `/api/auth/home-login/authorize` and `/api/auth/home-login/callback`
  with one-time values in the query. Cognis does not log them. Configure the access log of
  your reverse proxy to leave out the query of these two paths, in nginx for example with a
  `log_format` that uses `$uri` instead of `$request`. A code from such a log is worth
  nothing: it works once, within a minute, and only together with the key of the instance
  that asked and a secret in the browser that began.
- Pass the `Origin` header of the browser on unchanged. Without it Cognis answers
  `wrong_address`.
- All controllers must have the same secrets key, as they need for everything else. It
  protects what the browser keeps between two steps.
- One client address can bring back 20 sign-ins per minute, so set
  `COGNIS_TRUSTED_PROXY_CIDRS` correctly here too.

`cognis_federation_home_logins_total` counts the sign-ins by outcome, `ok` or `failed`.
It does not say why, because `/api/metrics` needs no sign-in and the reason would tell
whom you trust. The log has it, with the instance, in the entry `A sign-in with a home
instance failed`: `not_trusted`, `unreachable`, `not_linked`, `another_person`,
`account_disabled`, `invalid_token`, `invalid_answer`, `wrong_nonce`, or `http_` and the
status with which the home instance refused. For the same reason these sign-ins are not in
the counters for requests between instances, nor in `cognis_federation_rate_limited_total`
on the home instance. It logs `Refused a request from another instance above the limit`
instead, and the other one gets `http_429`.

### Apps from other instances

Trusted instances exchange the apps that their people offer, below
`/federation/v1/packages`. Your controllers read the listing of every trusted instance each
hour, and in the background when somebody opens the Store. An archive has at most 20 MB. It
is downloaded when somebody opens the page of an app, to read what it can do, and again when
somebody gets it; only then it is stored. An archive that nobody here uses is deleted again
after a day, and downloaded again when somebody gets the app. A proxy in front of the
offering instance must allow answers of that size.

One instance can add about 50 versions of apps in a day, whoever asks for them. Versions that
you have already count when somebody else gets them that day. An app has at most 20 MB packed
and 20 MB unpacked, so 50 of them hold at most about 2 GB. More is refused with
`import_limit`, and the controller logs `import limit reached` with the instance. If you see
this without a reason, stop trusting it.

`cognis_federation_package_listing_reads_total` counts the listings that were read, by
outcome. `failed` means that the instance did not answer, or that its answer was no listing.

### Short handles on another domain

People can use a [short handle](settings.md#a-short-handle-on-your-own-domain) such as
`@alice@example.org` although Cognis runs at `cognis.example.org`. For that, the web
server of `example.org` must answer `/.well-known/webfinger` over HTTPS, directly and
without a redirect. There are two ways.

**Forward the path to Cognis.** This covers everybody whose short handle has their
username as its name. With nginx:

```nginx
location = /.well-known/webfinger {
    proxy_pass https://cognis.example.org;
    proxy_ssl_server_name on;
}
```

By forwarding, the domain accepts whatever this Cognis says: everybody here can use
their own username on the domain. It needs `federation.mode` `open`.

**Serve the answers yourself.** One person needs one small JSON file, which
**Settings → Account** shows. For several people the server has to choose the file by the
query parameter `resource`:

```nginx
# At the http level:
map $arg_resource $webfinger {
    default                          "";
    "acct:alice@example.org"         alice.json;
    "acct%3Aalice%40example.org"     alice.json;
}

# In the server block of example.org:
location = /.well-known/webfinger {
    default_type application/jrd+json;
    if ($webfinger = "") { return 404; }
    root /var/www/webfinger;
    try_files /$webfinger =404;
}
```

A server that answers with the same file whatever is asked for would give this person
every name on the domain that they claim. Other Cognis instances ask the domain again
within a day, so a change needs no other step. With `federation.mode` `allowlist`, add
the domain to the trusted instances as well, here and on the other instances that use
it; otherwise it is not asked.

### Conversations with people elsewhere

The owner's instance runs the conversation and keeps its only copy. The other instance
reads it below `/federation/v1/channels/` when the person opens it and after every notice
about a change. While the agent works, notices are sent at most every two seconds and are
not repeated. Each read counts for the limits per person and per instance above.

Migration `242_federated_channels` lets the table `app_channel_deliveries` name a person
on another instance. SQLite writes the table again for that. While an older controller of
the same installation still runs, it cannot deliver messages to people elsewhere; the
newer one does. A downgrade ends these conversations.

### Agents of other instances

People here can chat with agents that people elsewhere shared with them. One controller
process asks the other instances about these messages, below `/a2a/v1/agents/`, when they
announce a change, and otherwise after 5 seconds, then less often, up to every 5 minutes. If it
stops, another one continues.

While somebody waits for an answer, their controller also keeps one connection open to
`/a2a/v1/agents/{agent}/tasks/{task}:subscribe` on the owner's instance. It brings the text
while the agent writes it, what kind of work it does, and questions at once. The rules for a
reverse proxy are those under **Shared documents**: no buffering, and
an answer may pause for 20 seconds. One replica holds at most 16 such connections for a person,
128 for an instance and 512 altogether, each for up to an hour. Without the connection everything
works, only the answer appears when it is complete.

With several replicas, the text reaches the one that serves the connection over Redis
(`COGNIS_REDIS_URL`), and nothing is stored there. Without Redis, a connection to another replica
than the one that runs the agent shows the state and questions, and no text before the end.

A message can carry 10 MB of files inside of the request. A reverse proxy must accept
16 MB for `/a2a/v1/` (nginx: `client_max_body_size 16m`), or messages with files fail with
`remote_agent_message_not_accepted` on the other side.

These turns use no model here. The other instance limits them with
`federation.a2a_max_concurrent_tasks_per_agent` and
`federation.a2a_tasks_per_principal_per_hour`.

### Agents and programs outside Cognis

While federation is active, people can add agents that are not on Cognis (see
[Creating agents](creating-agents.md#agents-outside-cognis)). `federation.mode`, the trusted
and the blocked instances hold for them by the origin of their Agent Card and of an OAuth token
endpoint: in `allowlist` add it to the trusted instances; when it is blocked or federation is
`off`, nothing is sent and running messages end.

Owners can give programs outside Cognis an access key for an agent. Keys do not depend on
federation: they work in every `federation.mode`, whatever the trusted instances are, and
without a federation key. They need only a public HTTPS address (`COGNIS_PUBLIC_BASE_URL`).
`a2a.access_keys_enabled` (on by default) turns them off for everybody: requests with a key then
get 404, new keys are refused, and the owners' key lists say that keys are off. A key whose
registered address is on the blocked instances gets 401, and its work is stopped.

With a public address and no federation key, Cognis still runs the background work of A2A
tasks: it settles and checks running tasks, and it sends push notifications to the addresses
that programs registered for their tasks with a key. These pushes go through the same HTTPS
client as federation traffic, with the same rules for private addresses and redirects, and are
not signed. Nothing signed goes to other instances until a federation key exists. To stop
the pushes as well, turn off `a2a.access_keys_enabled`.

**Upgrading.** Before this change, `off`, an allowlist without the key's address, or a missing
federation key refused keys. Keys that were not revoked work again after the upgrade. If you
relied on that, revoke those keys before you upgrade, because the setting exists only after it;
then `a2a.access_keys_enabled` set to `false` refuses every key.

A trusted origin is trusted for everything that [the settings](settings.md#federation) describe.
An origin that does not run Cognis gets nothing else from that, because it cannot sign a request.

For access keys, the blocked instances rest on the word of the owner. The owner of a key writes
down where the program runs, and nobody proves it: Cognis does not check from where a request
with the key comes. So the list keeps honest owners inside your rules, but it does not keep a key
from working. Only `a2a.access_keys_enabled` ends all keys for everybody. To end those of one
person, disable the account.

An installation without a public HTTPS address has no access keys.

**Outbound.** Controllers call the hosts that people enter, over HTTPS and only at public
addresses. The private destinations and the CA file above apply here too. An agent that answers
only when it is done holds the connection of the controller for up to 10 minutes. For tasks, one
controller asks after 5 seconds, then less often, up to every 30 seconds.

**Inbound.** Programs use the paths below `/a2a/v1/` as other instances do, with an
`Authorization` header that a reverse proxy must forward. `message:send` can take 50 seconds, so
the proxy must wait at least 60 seconds for an answer. Wrong keys are counted per client network
(60 a minute) and per key (10 a minute) in each controller. All requests with a key from one client network
share twice `federation.inbound_requests_per_minute`, separately from signed requests. Set
`COGNIS_TRUSTED_PROXY_CIDRS` correctly, or all programs share the limit of the proxy. In
`cognis_federation_rate_limited_total` the scopes are `program_client`, `access_key_address`,
`access_key` and `program`.

**Push notifications** go from one controller to the registered address of a program, at public
addresses only. It tries 12 times in about an hour. After a revoke no new one begins, but one that
was on its way already can still arrive. It says only that the task is in some state.

Migration `249_external_agents` adds the tables `external_agents`, `agent_access_keys` and
`a2a_pushes`. In `a2a_tasks` and `a2a_remote_tasks` a row can now name one of the new
principals instead. SQLite writes these two tables again. Controllers of the release before
continue to work with their own rows during a rolling upgrade. Let people add external agents and
issue keys only when all controllers are upgraded: an older one does not know the new rows. A
downgrade deletes the external agents, the keys and the records of their messages. The
conversations stay.

### Delivery and retention

One controller process delivers events, and one reads what changed elsewhere. If
it stops, another one continues, and an event can then arrive twice, which changes
nothing. When an instance does not answer, Cognis tries again after 1 minute, then
after twice as long each time, up to 6 hours. Other instances are not delayed.
The controller gives up on events that are older than 14 days when the instance
also failed for 14 days. While federation is off or the instance is blocked, events
wait, and a pause of more than a few hours does not count.

The database keeps at most 10,000 instances and forgets each of them 30 days after
the last contact. Instances that something here refers to, such as a waiting event,
are always kept, also above this number. It keeps at most 1,000 changes
from one instance that wait to be read, and as many that wait to be applied here, for
up to 14 days.

People on other instances are remembered with their name, bio and a copy of their
avatar. Cognis reads a profile again when its instance announces a change, and
otherwise once a day while somebody here uses it. After 30 days without use it
forgets the profile, except of people with whom something is actively shared or who can
still read a conversation. The copy of a trusted instance's directory holds at most 5,000 people. It is read every
hour and dropped after a day without an answer, or as soon as one of the two instances
stops trusting the other. `manage_federation` with `instance_detail` shows its age and
size (`directory_read_at`, `directory_people`). Items that their owner ended are removed after 30
days. Declined items stay, so that a late event cannot bring them back.

At most 20 items from one instance, and 100 in total, wait for the same person's
answer. Further ones are dropped, and the sender is not told. An item that its owner
withdraws before the person reacted keeps its place for 24 hours after it arrived, so
nobody can cause endless notices by withdrawing and sending again. `manage_federation`
shows how many items were dropped (`dropped_items`).

Prometheus metrics: `cognis_federation_inbound_requests_total`,
`cognis_federation_rate_limited_total`, `cognis_federation_inbound_events_total`,
`cognis_federation_outbox_events_total`, `cognis_federation_outbound_requests_total`,
`cognis_federation_discovery_fetches_total`, `cognis_federation_directory_reads_total`,
`cognis_federation_package_listing_reads_total`,
`cognis_federation_incoming_items_total`, `cognis_federation_document_streams`,
`cognis_federation_project_streams`,
`cognis_a2a_tasks_total` (messages to agents here, by how they ended),
`cognis_a2a_remote_tasks_total` (messages to agents elsewhere), `cognis_a2a_task_streams`
(connections of other instances that follow agents here) and
`cognis_a2a_remote_task_streams` (the other direction). No label names an
instance or a person. For one instance, use `manage_federation` with `instance_detail`.

## Vault connections

Each user connects their own Bitwarden or Vaultwarden vault in **Settings →
Credentials → Vault connections**. Agents can then link vault items as
credentials without Cognis storing the values (see
[Linked vault credentials](tools-and-skills.md#linked-vault-credentials)).
Vault connections are not deployment configuration:

- No environment variable, mounted file or Helm value configures a vault, and
  the feature needs no new runtime environment reads or deployment variables.
- The vault account (email, API client ID and secret, master password) is a
  `bitwarden_account` credential, stored encrypted like any other credential.
  Only its owner can create it; agents can never request, be granted or read it.
- A connection is a per-user database record. `bitwarden_us` and `bitwarden_eu`
  select the Bitwarden cloud; `custom` takes any `https://` base URL, for
  example `https://vault.example.org`. Plain `http://` is refused.
- Cognis has verified `custom` only against Vaultwarden 1.38.0 (a contract test).
  The Bitwarden cloud servers are marked **unverified** in the UI: no test has
  ever run against a live Bitwarden cloud account. Test a connection before you
  rely on it.

### Network and TLS

Every controller replica needs outbound HTTPS to the vault; executors never
contact it. For `custom` that is the host and port of the base URL (paths
`/identity`, `/api` and `/events`). For the cloud it is `identity.`, `api.` and
`events.` under `bitwarden.com` (US) or `bitwarden.eu` (EU). The vault client
honors the standard proxy variables such as `HTTPS_PROXY` and `NO_PROXY`.

Certificates are verified against the Python `certifi` bundle, not the
operating system store. To trust a private certificate authority, set the
standard `SSL_CERT_FILE` (or `SSL_CERT_DIR`) in the controller environment. It
replaces the bundle for every HTTPS client the controller builds with `httpx`,
so the file must also contain every public authority the controller needs. A failed handshake shows as `tls_error`.

### Replica identity

A replica signs in to the vault as its own device named `Cognis (<replica>)`;
the device identifier is derived from the connection ID and the replica
identity. The replica identity is `COGNIS_CONTROLLER_ID` when it is set,
otherwise the hostname. Set a stable `COGNIS_CONTROLLER_ID` per replica, as the
Helm chart does with the pod name; with a name that changes at every restart,
Vaultwarden gets a new device each time and its device list grows.

### Runtime behavior

- A replica keeps one client per connection in memory. It signs in on first use,
  unlocks in the background, and closes the client after about an hour without
  use. The client holds an encrypted snapshot of the vault and decrypts single
  fields on demand. The database keeps no vault values: a linked credential
  stores only the connection and item IDs, its label (by default the item name)
  and the item's first website origin.
- Every use re-reads the connection and its account credential. Editing,
  disabling or deleting a connection, or replacing its account, takes effect on
  every replica at the next use; no restart is needed.
- The vault is re-checked at most every 30 seconds. While it is unreachable, a
  replica keeps resolving linked credentials from the copy of the vault it
  already holds, for up to 24 hours after its last successful check; a replica
  that never loaded the vault has nothing to serve. After that the connection
  reports `snapshot_expired`, and a resolve fails with the tool error
  `credential_source_unavailable`. Browsing a vault with `list_credentials`
  returns `source_stale` while a copy within that limit exists but could not be
  re-verified, and `source_unavailable` otherwise; requesting a new link is
  refused the same way (`credential_source_stale`, `credential_source_unavailable`).
- A replica compares the values used by MCP servers of the executors connected to it
  about once a minute. That adds at most one small request per connection and
  replica each minute, reads values from the copy it holds and reports nothing.
- Each field handed to a tool or an MCP server is reported to the vault's event log as
  "Cipher Client Viewed". Reporting is best-effort: it never blocks a resolve, and a batch that
  cannot be sent is dropped (counted in `cognis_vaultwarden_view_events_total`).

### Health and metrics

Each connection's owner sees its state in Settings and in
`/api/v1/credential-stores` (`replica_state`, `last_ok_at`, `last_error_code`).
The controller stores `last_ok_at` and `last_error_code` on the connection, at
most once a minute per state. These internal codes are `auth_failed`,
`unreachable`, `tls_error`, `unsupported_kdf`, `protocol_error`, `rate_limited`,
`account_missing`, `account_invalid` and `snapshot_expired`, never a server
message; they are not the error codes agents see.

The unauthenticated `GET /api/health` and `/api/health/providers` span every
user's connections, so they name none: `providers.credentials.details.vaultwarden`
(`/api/health`) or `credentials.details.vaultwarden` (`/api/health/providers`)
holds only the number of connections this replica holds per state, for example
`{"ready": 1, "error": 2}` (states `unlocking`, `ready`, `stale`, `error`). The
`credentials` provider is `degraded` while any connection is unlocking, stale or
in error. Resolutions are counted in `cognis_credential_source_resolutions_total`
and timed in `cognis_credential_source_resolve_duration_seconds`.

### Database migrations

The feature adds migrations 230 (`source` and `external_ref` columns on
`credentials`), 231 (`credential_store_connections`) and 232
(`credential_store_operators`). Existing credentials stay built-in.

- With `COGNIS_SCHEMA_MODE=auto` (the default outside HA), startup bootstrap
  creates the equivalent schema idempotently (it does not run the Alembic
  revisions); no manual step is needed.
- With `COGNIS_SCHEMA_MODE=validate` (the default in HA mode, and required there),
  startup does not change the schema and refuses to start on an incompatible one.
  Run `cognis-controller db upgrade` before starting the new version; the Helm
  chart does this in its pre-install/pre-upgrade migration Job when
  `migration.enabled` is set, which HA requires (see *Upgrades*).

## Local development

The simplest local run uses `uvx`:

```bash
uvx cognis-controller
MNEMORY_JWT_PUBLIC_KEY=~/.cognis/keys/public.pem uvx mnemory
INTARIS_JWT_PUBLIC_KEY=~/.cognis/keys/public.pem uvx intaris
```

For development from a checkout:

```bash
uv pip install -e ".[dev]"
uv run cognis-controller serve
```

The published `cognis-controller` package is remote-WebSocket-only. If the
controller must run local in-process or subprocess tools, install the executor
package as well:

```bash
pip install "cognis-controller" "cognis-executor[full]"
```

There is no `local-executors` extra. The official controller image intentionally
contains no local executor runtime, so it must connect an external or sidecar
executor. Persisted local executor rows are shown as unavailable until that
package/process is installed and connected.

## Docker controller

Run the remote-only controller with a persistent data volume:

```bash
docker run -d \
  --name cognis \
  --add-host=host.docker.internal:host-gateway \
  -p 8080:8080 \
  -v cognis-data:/data \
  -e COGNIS_DATA_DIR=/data \
  -e COGNIS_MNEMORY_URL=http://host.docker.internal:8050 \
  -e COGNIS_INTARIS_URL=http://host.docker.internal:8060 \
  ghcr.io/cognisrun/cognis:latest
```

On Linux, `--add-host=host.docker.internal:host-gateway` lets the container reach services running on the Docker host.

## Local Compose deployment

For local personal use, demos, development, and implementation-test feedback
loops, Cognis also ships a single-instance Local Compose deployment:

```bash
cp .env.local.example .env.local
# Fill COGNIS_LOCAL_LLM_BASE_URL and COGNIS_LOCAL_LLM_API_KEY.
set -a
source .env.local
set +a
make local-compose-build
make local-compose-up
make local-compose-wait
make local-compose-seed
make local-compose-executor-up
```

This starts local Qdrant, published Mnemory/Intaris images, a Cognis controller
built from the checkout, and a WebSocket executor built from the checkout. The
seed step configures a single-user Cognis instance with an env-authenticated
OpenAI-compatible provider and a dummy local agent.

Local Compose uses local SQLite/data volumes and is intentionally not a
production high-availability topology. Use `make local-compose-reset` only when
you intend to destroy all local users, secrets, conversations, memory, Intaris
events, Qdrant vectors, and executor browser profiles.

See [Local Compose Deployment](local-compose.md) for the full environment
contract and executor options.

## WebSocket executors

Create a WebSocket executor in `Settings -> Executors`, generate a token, and run the executor image:

```bash
docker run -d \
  --name cognis-executor \
  -v cognis-executor-home:/home/cognis \
  -e COGNIS_CONTROLLER_URL=wss://cognis.example.com/api/executor/ws \
  -e COGNIS_EXECUTOR_TOKEN=eyJ... \
  ghcr.io/cognisrun/cognis-executor:latest
```

Use `wss://` for remote executors. Plain `ws://` is only appropriate for localhost or trusted local development networks.

## Stateless versus stateful executors

Use a stateless executor when:

- the work is ephemeral
- no browser login state is needed
- files can be fetched or generated per task
- the executor can be replaced at any time

Use a persistent executor home when:

- browser profiles should survive restarts
- code workspaces or generated files should persist
- LSP, package, or build caches matter
- a channel adapter needs local identity or helper service state

The published executor image uses `/home/cognis` as its persistent home.

## Reverse proxy and TLS

Put Cognis behind a reverse proxy for public deployments. The proxy should support:

- HTTPS for the web UI and REST API
- WebSocket upgrade for chat and executor connections
- request body limits appropriate for artifacts and uploads
- long-lived WebSocket timeouts

Set `COGNIS_TRUSTED_PROXY_CIDRS` to the comma-separated CIDRs of the immediate
reverse proxies. Cognis uses this setting for forwarded schemes, Secure cookies,
WebSocket origin checks, and the client addresses that public links and federation
limit. Trusted proxies must replace untrusted
`X-Forwarded-Proto` values and sanitize all forwarded headers.

Remote executors should connect to `wss://<host>/api/executor/ws`.

### Native binary transfers

Upgraded executors transfer file bodies over ordinary streaming HTTP rather than
embedding base64 in WebSocket RPC. Executors must reach the controller's
advertised public URL at `/api/v1/transfers` and the authorized artifact download
URLs. No inbound executor port is needed. Upgrade both peers for large-file
support; older peers keep their existing compatibility transport.

Do not buffer entire upload requests at the reverse proxy or configure an
artifact-size ceiling on the transfer and artifact-upload routes. Allow streamed
responses and suitable inactivity timeouts. Parser, rendering, tool-execution,
disk-capacity, and provider limits remain independent constraints.

Multiple controllers must share artifact storage (S3 or a shared filesystem);
load-balancer affinity cannot make controller-local files shared. Use shared
signing material so authorized downloads remain valid across replicas.

Native S3 writes use multipart uploads. In addition to the existing object
read/write/delete permissions, allow multipart abort and
`s3:ListBucketMultipartUploads` for abandoned-upload cleanup. Configure a bucket
lifecycle rule to abort incomplete multipart uploads as a further safeguard.
These IAM and ingress changes are deployment work, not automatic consequences
of upgrading application code.

### Artifact compression

`COGNIS_ARTIFACT_COMPRESSION` (Helm: `artifacts.compression`) controls how new
artifact bytes are stored. It is `none` by default; `zstd` tries to compress
every new or rewritten object of at least 4 KiB that is not compressed already
and keeps the compressed form only when it saves at least 20%. That covers text,
JSON, Rich documents, databases (DuckDB, SQLite), tar archives, PDFs, WAV, BMP
and other binary data, including objects stored as `application/octet-stream`.
Formats that carry their own compression are stored as they are: images other
than BMP, TIFF, SVG and icons, audio other than WAV and AIFF, video, WOFF fonts,
zip, gzip, bzip2, xz, zstd, 7z, rar and brotli archives, office documents
(OOXML, ODF, iWork), Java and Android packages and Apple disk images. Content
whose first bytes identify such a format (for example a zip or gzip file stored
as `application/octet-stream`) is stored raw too, without spending CPU on it.
Recording uploads are always raw. Streamed writes choose the form from their
first 64 KiB. Existing objects are converted only by the backfill below.

Compression is transparent. Downloads, signed and public URLs, range requests,
`artifact_read`, deliverable rendering, knowledgebase indexing and executor
transfers all receive the original bytes, decoded by the controller; recorded
sizes and hashes remain those of the original bytes. A compressed object is
stored beside its logical name as `{namespace}/{object_id}/{filename}~zst`, so a
plain copy of the bucket or directory (for example an rclone backup) restores
it as-is. Turning compression off affects new writes only; compressed objects
stay readable. Full tool outputs are artifacts too (namespace `tool-outputs`)
and follow the same setting.

The `COGNIS_TOOL_OUTPUT_BACKEND`, `COGNIS_TOOL_OUTPUT_S3_*` and
`COGNIS_TOOL_OUTPUT_MAX_SIZE_MB` settings are deprecated. Tool outputs are saved
once, as temporary artifacts whose anchors are stored in the database, and
expire after `COGNIS_TOOL_OUTPUT_TTL_HOURS` (default 168). The old settings now
point only at the read-only legacy store with outputs saved by earlier releases,
which their maintenance empties within that TTL. Once no `*.txt` or
`*.anchors.json` objects remain directly under its `tool-outputs/` prefix, a
dedicated legacy bucket (default `cognis-tool-outputs`) or
`{COGNIS_DATA_DIR}/tool-outputs` directory can be deleted. Never delete a bucket
the artifact store also uses, and keep the settings until a release removes
them. Upgrade all controller replicas together: an old replica cannot read
outputs saved by a new one.

Readers look up the original name first and fall back to the `~zst` name, so
on S3 the controller credentials need `s3:ListBucket` on the artifact bucket:
without it S3 answers a missing key with `403 AccessDenied` instead of `404`,
and compressed objects cannot be reached. MinIO root or bucket-owner
credentials already have it. Each write also removes the other form of the
same file, which adds one delete request per write even with compression off.

Enable it in two steps:

1. Deploy a release that contains this option with `none` and wait until every
   controller replica runs it. Every replica of that release can read compressed
   objects.
2. Set `zstd` and restart the controllers. During a mixed rollout an older
   replica cannot read objects that a newer replica wrote compressed, so never
   enable it in the same rollout that introduces the release.

Watch `cognis_artifact_compression_writes_total{outcome}` and
`cognis_artifact_compression_bytes_total{kind="original"|"stored"}` to see the
effect. To roll back, set `none`. Do not downgrade the controller below this
release after enabling compression: older releases cannot read `~zst` objects.
If a downgrade is unavoidable, first decompress each `*~zst` object to its
name without the suffix (for example with `zstd -d`) and remove the `~zst`
copy.

#### Compressing existing objects

Objects written before compression was enabled, or before this policy covered
binary data, stay raw until an operator runs the backfill. It reads candidates
from the `artifacts` and `deliverables` tables (live artifacts and
non-superseded deliverables; recordings and staged uploads that are not attached
yet are skipped), largest first, and needs `COGNIS_ARTIFACT_COMPRESSION=zstd`.
On S3, an object whose compressed form exceeds 5 GiB is left raw (`too_large`).
Run it inside a controller pod so it uses the same database and storage
settings:

```bash
# Report candidates, how many are still stored raw, and estimated savings.
kubectl exec -n <namespace> <controller-pod> -- cognis-controller artifacts compress-backfill --dry-run
# Compress, optionally limited.
kubectl exec -n <namespace> <controller-pod> -- cognis-controller artifacts compress-backfill \
  --min-size 1048576 --limit 500
```

Options: `--min-size` (bytes, default 4096), `--namespace` and `--purpose`
(repeatable; `--purpose deliverable` selects deliverable payloads), `--limit`
(largest N candidates), `--min-age-minutes` (default and minimum 60; skips
records updated more recently, because a record can be committed before its
bytes finish uploading) and, for the dry run, `--sample` (how many raw objects spread
over all sizes are compressed in memory for the estimate, default 20). The
command prints one line per object and totals at the end; it exits with 1 if
any object failed.

Each object is converted one at a time in a separate process, not on the
controller event loop, and uses the pod's CPU and temporary disk for the
compressed copy. The backfill creates the `~zst` form beside the raw one (it
never replaces an existing `~zst` object), decodes the stored copy and compares
its SHA-256 with the raw bytes, and only then deletes the raw form, provided it
has not changed meanwhile. If the raw form was rewritten during the conversion,
the backfill withdraws its own copy and reports `changed`; a different `~zst`
form that already exists is left alone (`conflict`); if the record was deleted
meanwhile, its copy is removed too (`deleted`). Readers find a valid form at
every step, so the command can be interrupted at any time and rerun: converted
objects report `already_encoded` and leftovers of an interrupted run are
completed. The backfill relies on stored files never being rewritten under the
same name once a record references them, which holds for artifacts and
deliverables (revisions and migrations use new names). If the process is killed
in the moment between publishing a copy and noticing that its record was just
deleted, that copy remains as an orphan object; no live data is lost. Recorded
sizes and hashes do not change. On S3 the backfill needs
conditional writes (`If-None-Match`), which AWS S3 and MinIO since late 2024
support. S3 presigned URLs issued for a raw object before its conversion stop
working; Cognis-signed URLs are unaffected.

### Storage inventory

Once per UTC day one controller (holding the `maintenance:storage-inventory`
lease; the others check every 15 minutes whether today's run is done) lists
the whole artifact bucket or directory and compares it with the database:

- It records each live artifact's and deliverable's stored bytes (all stored
  forms of its data files; metadata sidecars and render caches excluded) where
  they are not known yet or have changed, for example after
  `compress-backfill`. Content written since this release records its stored
  bytes at write time; streamed uploads are measured by the inventory.
- It writes the day's `storage_usage_daily` snapshot per instance, owner and
  project, which the Library's Analysis tab uses for the compression ratio
  coverage and **Stored over time**. A rerun on the same day replaces it.
- It reports, without deleting anything, **orphaned objects** (under a prefix
  that no artifact, deliverable, avatar, feedback payload, skill asset or
  deliverable preview owns) and **missing objects** (live records whose data
  file is absent; an earlier measurement of such a record is cleared). Objects
  and records younger than one hour are never reported, because an upload may
  write its bytes before or after its record.

The bucket must hold only Cognis artifacts, and the credentials need
`s3:ListBucket`. Listing runs in a worker thread and no database session stays
open while it runs. To run the inventory right away, for example after an
upgrade, run it inside a controller pod:

```bash
kubectl exec -n <namespace> <controller-pod> -- cognis-controller artifacts inventory
```

It prints the listed objects and bytes, how many rows it measured, and the
orphaned and missing objects per namespace. Only one inventory runs at a time
(lease `maintenance:storage-inventory:run`); while a controller's run is in
progress the command exits with status 1 and asks you to try again. Prometheus metrics are set by the
controller replica that ran the inventory:
`cognis_storage_stored_bytes{namespace,category}` (`head`, `older`,
`temporary`, `other`, `orphan`; namespaces nothing owns are labelled
`unknown`), `cognis_storage_orphan_bytes` and
`cognis_storage_inventory_completed_timestamp_seconds`. A replica keeps its
values after another replica takes over, so read the values of the replica with
the newest completion timestamp, and alert when the newest completion is older
than 48 hours. A run started with the CLI writes snapshots but sets no
controller metrics; they appear with the next day's run.

### Content Trash and the reference index

One controller (lease `maintenance:content-lifecycle`, every 5 minutes) purges
Trash entries whose period (`content.trash_retention_days`) has ended: it checks
again that nothing uses the content, turns the rows into tombstones, deletes
their outgoing references and dependent metadata, and leaves the bytes to the
artifact maintenance pass (lease `maintenance:artifacts`), which deletes each
tombstone's object prefix and then its row. Restored and purged entries are
listed for 90 days. Trashed content keeps its bytes, so the storage inventory
counts its objects as `other`, never as orphaned. The same pass tombstones step
drafts that a later write replaced (status `superseded`) once nothing uses them;
they keep their payload until then. Drafts replaced before this release already
lost their payload and are released on the first pass unless something uses
them.

Upload expiry (artifact maintenance) runs the same in-use check: an expired
temporary upload that a document, schedule, comment, workflow or job uses
becomes an attachment instead of being deleted. Expiry waits while any document
revision is not indexed yet. Controllers of an earlier release keep expiring
uploads and deleting replaced drafts the old way while they run, which can
remove content a document uses: stop them before controllers of this release
start (a recreate rollout), not during a rolling upgrade.

Deleting and purging need the **reference index**: the artifact and document
references stored inside each document revision's payload (`content_references`).
New revisions are indexed when they are written, and new video jobs record the
files they read. Revisions written before the upgrade, and video jobs still
running from before it, are indexed by the same maintenance pass; until all of them are
indexed, deleting answers `references_not_ready` (503), purging waits and so
does upload expiry. A release that changes what the index extracts indexes
every revision again the same way. To index right away after the upgrade, run
inside a controller pod:

```bash
kubectl exec -n <namespace> <controller-pod> -- cognis-controller artifacts references-backfill
```

It reads every document revision once (payload files from object storage, no
database session open while reading), prints how many revisions and references
it indexed, lists payloads that could not be read (they render nothing and are
indexed without references) and storage errors (retried on the next run, exit
status 1), and whether deleting is enabled. Reruns read only what is not indexed
yet.

Every chat that shows a file is recorded (`chat_attachments`): a message that
attaches it, and a fork whose copied history shows it. A file reused in another
chat is therefore in use there too. Attachments made before release 209 are
only in each chat's history in Intaris. On an installation that had chats
before the upgrade, deleting or purging any file answers `references_not_ready`
until the chat attachments backfill has completed once; so does deleting a
document with a chat copy or files of its own. New installations are marked
complete when they start. Run it once after every controller runs this release:

```bash
kubectl exec -n <namespace> <controller-pod> -- cognis-controller artifacts chat-attachments-backfill
```

It reads the user messages of every root session of every live conversation
from Intaris (`--concurrency` conversations at a time, default 4, one request
at a time each; no database session open while reading) and records each file
and chat once. It prints the conversations and sessions read, sessions Intaris
does not know, attachments found and newly recorded, and conversations it could
not read. A conversation counts as unread when Intaris reports a gap in one of
its histories or a stream disappears while it is read. A run with unread
conversations exits with status 1 and keeps its place: a rerun resumes after
the last conversation read without a failure. The first run that reads every
conversation enables deleting files.

Releases before migration 210 do not record the files a fork shows. Downgrading
the schema below 210 removes the completion marker, so after a later upgrade
the backfill runs again. A rollback that runs an earlier release on the current
schema (for example a binary-only rollback in `auto` schema mode) does not: in
that case, before upgrading again, delete the settings
`internal.chat_attachments_backfilled_at` and
`internal.chat_attachments_backfill_cursor`, then run the backfill once every
controller runs this release.

Metrics: `cognis_content_trash_total{kind,scope,actor_kind}`,
`cognis_content_restore_total{kind}`, `cognis_content_purge_total{kind,result}`
(`purged`, `in_use`, `deferred`), `cognis_content_purge_bytes_total`,
`cognis_content_in_use_blocks_total{actor_kind,ref_kind}` and
`cognis_content_references_backfill_rows{outcome}`. The invariant report
(`/system/invariants`) includes `content_trash_mirror_pairs`,
`content_trash_rows_without_entry` and `content_trash_entries_without_rows`.

Lifecycle rules run in one sweep at a time under the lease
`maintenance:content-lifecycle-rules`; the lease holder checks every 5 minutes
whether a sweep is due. Settings (admin, applied on the next sweep):
`content.lifecycle_enabled` (on by default, but an upgrade keeps a stored value;
rules and previews stay available while it is off), `content.lifecycle_sweep_minutes` (60, 5–1440),
`content.lifecycle_max_trash_per_sweep` (500, 1–10,000; the rest waits for
the next sweep). A sweep acts only while
the reference index is complete and the chat attachments backfill has finished;
until then each rule's run is recorded as `not_ready` and previews report
`ready: false`. Each rule's run is recorded as `running` before the sweep removes
anything, each removal's run item is written in the same transaction as the
removal, and the counts and other items are saved after every page; a run left
`running` by a stopped controller becomes `interrupted` on the next sweep, and
its items are then the complete record of what it removed. Sweeps read
candidates in pages of 2,000 documents, never hold a
database session while they plan or while Trash moves content, and every
removal goes through Trash with its in-use check, so a sweep that overlaps
another after a lease loss cannot remove anything twice. Metrics:
`cognis_lifecycle_sweep_seconds{outcome}`,
`cognis_lifecycle_rule_matches_total{level,mode,state,action}`,
`cognis_lifecycle_rule_trashed_total{level,mode,action}`,
`cognis_lifecycle_regex_timeouts_total` and `cognis_lifecycle_sweep_capped_total`.
Alert when one sweep trashes more than five times the median of the last 7
days, or when sweeps stay capped for a day. Logs carry rule, run and sweep IDs
and counts, never titles, file names, label values or patterns.

## Kubernetes and high availability

The Helm chart at [`deploy/helm/cognis`](../../deploy/helm/cognis/) supports the
same image in simple, production single-replica, and HA configurations. HA uses
two or more controllers behind one public Service and Ingress; a headless
Service exists only for controller discovery.

HA requires PostgreSQL, S3-compatible artifact and tool-output storage, shared
external crypto/signing material, and a successful migration Job. Redis remains
optional and is configured only through `COGNIS_REDIS_URL`. It is recommended
for full realtime multi-controller UX and lower Intaris read amplification, but
is not part of readiness or correctness. The supported Redis-free profile shows
remote durable progress and recovers final canonical content from Intaris; the
Redis-enabled profile additionally relays volatile runtime detail and shares the
raw event cache. See [High availability](high-availability.md).

Canonical event-cache retention and compression are configurable independently
of the Redis URL. Defaults keep hot conversations warm for one sliding hour and
compress JSON values of at least 64 KiB before applying the 2 MiB stored-value
limit:

```text
COGNIS_EVENT_CACHE_TTL_SECONDS=3600
COGNIS_EVENT_CACHE_SLIDING_TTL=true
COGNIS_EVENT_CACHE_COMPRESSION_ENABLED=true
COGNIS_EVENT_CACHE_COMPRESSION_THRESHOLD_BYTES=65536
COGNIS_EVENT_CACHE_MAX_VALUE_BYTES=2097152
```

Compression uses a bounded versioned wire format and a hard 16 MiB
decompressed-value limit. Disabling Redis retains the configured local L1
policy; Redis and codec failures remain cache misses rather than readiness or
request failures.

### Chat attachment size

`COGNIS_ATTACHMENT_UPLOAD_MAX_SIZE_MB` (default `200`) is the largest file a
chat attachment upload accepts. Clients read it from
`GET /api/v1/artifacts/upload/limits` and reject larger files before uploading.
The controller rejects a request whose declared `Content-Length` is too large
before reading it. A streamed or under-declared body is cut off once it passes
the limit (plus 1 MiB for multipart framing), so at most that much reaches the
pod's temporary disk before the 413. Each file is one request, so a
proxy read timeout (Traefik defaults to 60 seconds) also limits how large a file
can be on a slow link.

### Trusted Mnemory evidence rollout

Trusted evidence is disabled by default. Enable it only after Cognis and
Mnemory contract versions are deployed together:

```text
COGNIS_TRUSTED_EVIDENCE_ENABLED=false
COGNIS_TRUSTED_EVIDENCE_OWNER_ALLOWLIST=
COGNIS_TRUSTED_EVIDENCE_MAX_ATTEMPTS=8
COGNIS_TRUSTED_EVIDENCE_MAX_AGE_SECONDS=3600
```

Evidence requires both `COGNIS_TRUSTED_EVIDENCE_ENABLED=true` and an effective
agent owner in `COGNIS_TRUSTED_EVIDENCE_OWNER_ALLOWLIST`. The allowlist is a
comma-separated list of owner email identifiers. Cognis trims and lowercases
each entry; an empty list selects nobody, and an empty entry between commas is
invalid. This list selects agent owners, not authenticated users. For example:

```text
# Initial rollout: no evidence markers, rows, or JWTs.
COGNIS_TRUSTED_EVIDENCE_ENABLED=false
COGNIS_TRUSTED_EVIDENCE_OWNER_ALLOWLIST=

# Canary one owner after both service contracts are deployed.
COGNIS_TRUSTED_EVIDENCE_ENABLED=true
COGNIS_TRUSTED_EVIDENCE_OWNER_ALLOWLIST=owner@example.com
```

The feature flag and owner allowlist control new evidence admission only.
Cognis stores each admission decision with the durable direct turn. The first
request for an idempotency key owns this decision.

A positive decision is also stored in the Intaris event marker and evidence
queue row. A queue worker uses this frozen decision after an authoritative
event reread. Its current feature flag and allowlist do not revoke the row.
Missing, malformed, negative, or unsupported admission data never creates
evidence.

Removing an owner stops new evidence admission for that owner. New-code workers
can still complete previously admitted rows. They reread the exact event and
make sure that the session, conversation, agent, user, owner, marker, and hashes
still match. A policy-fingerprint difference creates a warning and metric. It
does not change readiness or reject a valid admitted row.

Use two rolling updates for the first activation:

1. Deploy the rolling-safe Cognis binary to all replicas with evidence disabled.
2. Make sure that all old binaries are gone.
3. Add the optional allowlist Secret reference and enable one canary owner.
4. Roll the two controller replicas one at a time.
5. Make sure that one ready Service endpoint remains during the complete update.
6. Make sure that both replicas report no active policy mismatch after the update.

Do not mix an old binary with active evidence admission. An old worker does not
understand the frozen admission decision. For configuration rollback, disable
new admission with another rolling update. Keep the rolling-safe binary until
all admitted rows are terminal.

For Helm deployments, configure the optional Secret reference without putting
owner identifiers in values files:

```yaml
trustedEvidence:
  enabled: true
  ownerAllowlistSecret: cognis-policy
  ownerAllowlistSecretKey: trusted-evidence-owner-allowlist
  maxAttempts: 8
  maxAgeSeconds: 3600
```

The referenced Secret must contain one comma-separated owner allowlist value.
The empty default selects no owners.

The controller writes only a versioned marker to the durable user event. The
remember queue rereads the exact Intaris event, derives a fresh 60-second
evidence JWT, and sends it only to `/api/evidence/remember/v1`. Queue payloads
contain assertions and hashes, not message content or tokens.

The copied Mnemory golden contract fixture is from
`mnemory/tests/contract/fixtures/evidence_remember_v1.json` at server commit
`3dda2c0494783b7e9a36e15094460513b150b343`; its SHA-256 is
`5e734a5597c40c0b7116b98253525774ef55d283c2cf9412896977ad3be8e407`.

Retry is bounded by both maximum attempts and maximum age. Accepted, replayed,
recovered, skipped, rejected, conflict, abandoned, and unavailable outcomes
are terminal for evidence. Ordinary user and assistant memory rows run only
after evidence reaches a terminal state, including abandoned or unavailable.
Evidence dispatch lease expiry returns to pending; ordinary ambiguous remember
behavior is unchanged.

The lifecycle is append → marker → deterministic evidence row → exact reread →
fresh JWT dispatch → retained terminal ledger → dependent ordinary rows. The
agent loop coordinates this sequence; marker, hash, reconstruction, and queue
policy live in focused core modules.

Roll out Mnemory first. Then roll out the rolling-safe Cognis binary with the
flag disabled. Enable the canary only after all Cognis replicas use this binary.

### External rolling-update watchdog

Internal image promotion discovers the currently present
`cognis/executor-<name>.yml` manifests in the GitOps repository. Each must contain
exactly one Cognis executor image and define the corresponding
`cognis-executor-<name>` StatefulSet. Controller and migration manifests remain
required. A not-yet-created executor manifest is not required by promotion.
CI checks every discovered executor image and its desired/ready replica count;
the expected executor pod total is their sum, not a fixed number of executors.
Promotion can change a subset when other manifests already have the target tag.

Run the watchdog on an independent management host with the approved cluster
access. Do not run it in a Cognis controller pod. Start it before the Argo sync
that changes the controller configuration:

```bash
python3 scripts/watch_statefulset_rollout.py \
  --namespace "$NAMESPACE" \
  --statefulset "$STATEFULSET" \
  --service "$SERVICE" \
  --health-url "$HEALTH_URL" \
  --target-image "$TARGET_IMAGE" \
  --application "$ARGO_APPLICATION" \
  --rollback-revision "$ROLLBACK_REVISION"
```

Set each variable from the approved deployment revision. Set
`ROLLBACK_REVISION` to the immutable previous healthy Git revision. The
watchdog passes these values as separate `kubectl` arguments.

The watchdog rolls back after three consecutive unsafe samples. Unsafe samples
include more than one unavailable controller, no ready Service endpoint, HTTP
503, another non-success status, and read failures. It also rolls back on
timeout. After rollback, make sure that one endpoint stayed ready and both
controller replicas are ready.

The HA chart uses two replicas, a StatefulSet rolling update, and a PDB with
`minAvailable: 1`. The StatefulSet controller replaces one ordinal at a time.
The external watchdog verifies availability during the update because the PDB
does not control normal StatefulSet replacement order.

## Single sign-on

People can sign in with accounts they already have: Google, Microsoft, GitHub,
GitLab, or a self-hosted identity provider such as Keycloak, Authentik,
Authelia, Zitadel, Kanidm, Pocket ID, Dex, Gitea or Forgejo, and hosted ones such
as Okta or Auth0. Configure as many as you like; the sign-in page shows a
**Continue with …** button for each. Password sign-in stays, so an administrator
can always get in when a provider is down.

1. Set `COGNIS_PUBLIC_BASE_URL` to the address people open Cognis at, for example
   `https://cognis.example.com`. It must use HTTPS; `http` works for `localhost`
   only.
2. Pick an ID for each provider (lower-case letters, digits and hyphens) and
   register Cognis at the provider as a web application with the redirect URI
   `https://cognis.example.com/api/auth/sso/<id>/callback`.
3. List the IDs and give each its settings:

   ```bash
   COGNIS_SSO_PROVIDERS=google,github,company

   COGNIS_SSO_GOOGLE_CLIENT_ID=...apps.googleusercontent.com
   COGNIS_SSO_GOOGLE_CLIENT_SECRET=...
   COGNIS_SSO_GOOGLE_HOSTED_DOMAIN=example.com      # optional: only this Workspace

   COGNIS_SSO_GITHUB_CLIENT_ID=...
   COGNIS_SSO_GITHUB_CLIENT_SECRET=...

   COGNIS_SSO_COMPANY_TYPE=oidc
   COGNIS_SSO_COMPANY_NAME=Company account          # the button says "Continue with Company account"
   COGNIS_SSO_COMPANY_ISSUER=https://id.example.com/realms/main
   COGNIS_SSO_COMPANY_CLIENT_ID=cognis
   COGNIS_SSO_COMPANY_CLIENT_SECRET=...             # omit for a public client
   ```

4. Restart the controller. It refuses to start with an incomplete provider.

| Variable `COGNIS_SSO_<ID>_…` | Meaning |
|---|---|
| `TYPE` | `oidc`, `gitlab`, `google`, `microsoft` or `github`. Defaults to the ID when the ID is one of these, otherwise `oidc` |
| `NAME` | Button label; defaults to the provider's name |
| `CLIENT_ID`, `CLIENT_SECRET` | The registration at the provider. The secret is required for Google, Microsoft and GitHub |
| `ISSUER` | `oidc` and `gitlab`: the `issuer` of the provider's `/.well-known/openid-configuration`, character for character; HTTPS (`http` works for `localhost` only). GitLab defaults to `https://gitlab.com` |
| `TENANT` | `microsoft`: your tenant ID or domain, or `organizations`, `common`, `consumers` |
| `HOSTED_DOMAIN` | `google`: only accounts of this Google Workspace domain |
| `URL` | `github`: the address of a GitHub Enterprise Server; empty means github.com |
| `SCOPES` | Requested scopes; default `openid email profile`, GitHub `read:user user:email` |
| `TRUST_EMAIL` | `oidc`, `gitlab`: `true` when the provider assigns every address itself but does not send `email_verified` |

Notes for common providers:

- **Google**: an OAuth client of type *Web application* in Google Cloud. Google
  vouches only for Gmail addresses and Google Workspace accounts; a Google account
  made with another address signs in once its owner linked it.
- **Microsoft Entra ID**: an app registration with a *Web* redirect URI and a
  client secret. With your own tenant every address in its directory counts as
  verified. With `organizations` or `common`, accounts of other tenants need the
  optional claim `xms_edov` before their address can link an account, and
  personal Microsoft accounts sign in once their owner linked them.
- **GitHub**: an OAuth app (or a GitHub App with *Request user authorization*).
  Cognis reads the user ID and the verified primary address.
- **Keycloak, Authentik, Authelia, Zitadel and others**: an OpenID Connect client
  with the authorization code flow; PKCE works with every one of them. If the
  provider does not mark addresses as verified, set `TRUST_EMAIL=true` only when
  people cannot choose their own address there.

With the Helm chart, list the providers in `sso.providers` and keep the client
secrets in a Kubernetes Secret (see the chart's README).

### Who can sign in

- **Accounts an administrator creates.** Settings → Users → **Add user**,
  without a password: the person signs in with any configured provider that
  vouches for their address. The first sign-in links the account to that
  provider account.
- **Accounts with a password** are never linked by email, because that would get
  past the account's own second factor. The person signs in with the password and
  links providers in Settings → Account → **Single sign-on**, with the
  authentication code if the account has MFA (with `security.mfa_policy` set to
  `required` it must); from then on either way works.
- **New people.** Nobody gets an account by signing in, unless their address is in
  a domain listed in `security.sso_auto_provision_domains` (Settings → System).
  Such accounts get the role `user` and no password.
- A disabled account cannot sign in. Removing a person at the provider does not end
  a Cognis session that already exists, and removing a link does not keep an
  account without a password out (it links again): to end access, disable the
  Cognis account.

The provider decides how people prove who they are, including the second factor;
the Cognis MFA policy applies to password sign-ins. Signing out of Cognis does
not sign the person out of the provider. Whoever administers a provider can sign
in to the accounts it vouches for: configure providers you trust with that.

The macOS app signs in through the same providers in a system sign-in window.
It must use the address in `COGNIS_PUBLIC_BASE_URL`.

### When a sign-in fails

The sign-in page says why. The controller logs `sso: sign-in failed` with the
provider, a code and a reason, never tokens or personal data. Settings → System
shows the last outcome of each provider.

| The page says | Check |
|---|---|
| … is not available right now | The issuer or tenant, the client secret, the redirect URI at the provider, and that the controller reaches the provider over HTTPS |
| This sign-in took too long or began in another browser | People open Cognis at `COGNIS_PUBLIC_BASE_URL`, cookies are allowed, and they finished within 10 minutes |
| There is no Cognis account for you here | Create the user without a password, or list their email domain |
| Your Cognis account has a password | Expected: sign in with the password and link the provider in Settings |
| … did not share your email address | The `email` scope (GitHub: `user:email`) and that the provider sends the address |
| … has not verified your email address | Verify it at the provider, or see `TRUST_EMAIL` and `xms_edov` above |
| Your Cognis account is linked to another … account | Settings → Users → Edit → **Unlink**, then sign in again |

Not supported: SAML, Sign in with Apple, roles from provider groups and single
logout.

## Multi-user hardening

For shared deployments, prefer WebSocket executors and disable local executor modes:

```text
executors.allow_in_process=false
executors.allow_subprocess=false
```

This keeps tool execution outside the controller process and makes executor trust boundaries easier to reason about.

## Backups

Back up:

- `COGNIS_DATA_DIR`, including JWT keys, federation keys, secrets key, SQLite
  database, and artifacts
- PostgreSQL database if using PostgreSQL instead of SQLite
- Knowledgebase vector storage, such as the configured Qdrant collection or the
  embedded `COGNIS_KNOWLEDGEBASE_QDRANT_PATH` directory, if the optional
  Knowledgebase feature is enabled
- Mnemory storage and vector data
- Intaris database and event store
- persistent executor homes if browser profiles or workspaces matter

Stop the controller before you copy or replace the SQLite database file. While it
runs, recent changes are in the `-wal` file next to it. For a backup without a stop,
use the `.backup` command of the `sqlite3` tool.

The secrets encryption key is required to decrypt stored secrets. Losing it makes encrypted secrets unrecoverable.

## Upgrades

Simple mode runs schema bootstrap on startup. Production can instead run
`cognis-controller db upgrade` before starting with
`COGNIS_SCHEMA_MODE=validate`. HA requires that migration/validation split.
A controller of the previous version that restarts after the migration does not start
again in that mode; see [Rolling upgrades and rollback](high-availability.md#rolling-upgrades-and-rollback).

Revision `110_conversation_lineage` is additive. It backfills only canonical
top-level fork/task provenance and adds owner-scoped lookup indexes. Apply it
before controllers aggregate transitive Work evidence.

Before upgrading production:

- back up Cognis, Mnemory, and Intaris data
- review release notes for schema or executor changes
- restart executors after controller upgrades when tool schemas or browser settings changed

### Preparing for 0.18.0

Review the upcoming notes in **Docs → What's new** before upgrading. Changes
since 0.17.1 include project collaboration and knowledgebase grants, document
revisions and access, notification inbox, inference routes, and persistent hooks.
Production/HA deployments must migrate and validate the database before admitting
work to the upgraded fleet. Backups must include artifact storage as well as
database state.

Upgrade Intaris alongside Cognis for the [planning-intent policy](chat-modes.md):
plan mode is not itself a strict read-only sandbox. Keep explicit read-only
restrictions where required. Upgrade executors for the current skill asset and
background-shell contracts. Follow the [hook rollout constraints](agent-hooks.md)
before mixing controller versions or attempting a downgrade. A Helm rollback
alone does not undo schema changes or reconcile active hook work.

Helm rollback does not reverse a completed database migration. Use
expand-contract migrations so old and new controllers can overlap safely.

## Systemd

Systemd unit templates for the controller and executors live in [`deploy/systemd/`](../../deploy/systemd/). Use these when you want long-running services without Docker.
