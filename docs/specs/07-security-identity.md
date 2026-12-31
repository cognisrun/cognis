# Cognis: Security and Identity

## Overview

Cognis is the identity authority for its agent control plane. It manages users,
agents, and service authentication. The controller is the sole gateway to
Mnemory and Intaris — executors never communicate with external services
directly.

## Authentication

### User Authentication

Users authenticate with Cognis to get a JWT:

```
POST /api/auth/login
  → 200 {token, expires_at, user}
```

Supported: email + password (**argon2id**), API key, single sign-on through the
configured identity providers, and for a linked account the home instance
instead of the password. Future: passkeys.

Password hashing: argon2id with `time_cost=3, memory_cost=65536 (64 MiB),
parallelism=4`. No bcrypt — argon2id is the modern standard.

**Home instance.** An account may be linked to one identity on another Cognis
instance that an administrator lists as trusted. Its owner links it after
confirming the password and the second factor. From then on that instance can
replace the password, and nothing else: the account's second factor, its role and
its state apply as after a password, and no account is created or matched by email
or username. `_issue_authenticated_session` stays the only place that issues a
session, and `finish_first_factor` the only way to it from either first factor.
[Federation](08-federation.md), section 16.2, has the protocol and its rules.

### Single Sign-On

Cognis signs people in through any number of identity providers next to the
password. Each one is infrastructure configuration (`COGNIS_SSO_PROVIDERS` and
`COGNIS_SSO_<ID>_*`, Helm `sso.providers`; see the deployment guide). Kinds:

| Type | Protocol | Covers |
|---|---|---|
| `oidc` | OpenID Connect, discovery from `ISSUER` | Keycloak, Authentik, Authelia, Zitadel, Kanidm, Pocket ID, Dex, Gitea and Forgejo, Okta, Auth0, OneLogin, AWS Cognito and any other OpenID provider |
| `gitlab` | OpenID Connect, `ISSUER` defaults to `https://gitlab.com` | GitLab.com and self-managed GitLab |
| `google` | OpenID Connect | Google accounts; `HOSTED_DOMAIN` limits it to one Workspace domain (`hd` claim) |
| `microsoft` | OpenID Connect | Microsoft Entra ID: one tenant (ID or domain), or `organizations`, `common`, `consumers` |
| `github` | OAuth 2.0 and the REST API | GitHub.com and GitHub Enterprise Server (`URL`) |

Apple and SAML are not supported.

**Protocol.** Authorization code with PKCE `S256` for every kind, `state`, and
for OpenID providers a `nonce`. Each provider has its own redirect URI,
`<COGNIS_PUBLIC_BASE_URL>/api/auth/sso/<id>/callback`, which also keeps one
provider's response from being taken for another's. A response that names an
issuer (RFC 9207 `iss`) must name this provider's. The ID token is verified
against the provider's JWKS (`RS256/384/512`, `ES256/384/512`; never a
shared-secret algorithm or `none`), with `iss`, `aud`, `azp`, `exp`, `iat` and
`nonce`. Google tokens may name the issuer with or without `https://`. Entra ID's
shared authorities report an issuer template: the token's `iss` must be the
template filled with its own `tid`. GitHub has no ID token: the subject is the
numeric user ID from `GET /user`, and the address is the primary one from
`GET /user/emails`. Metadata and keys are cached for an hour, refreshed at most
once a minute for an unknown key, and kept through a failed refresh; with nothing
cached a provider that is down is asked again after five seconds. The token
request is never retried.

**Flow.**

```
GET  /api/auth/methods                → {sso: [{id, name, type}]}
GET  /api/auth/sso/<id>/start         → 303 to the provider (?return_to=<path>; native: ?client=native&handoff=<S256>)
GET  /api/auth/sso/<id>/callback      → 303 to the web app (/login?sso=return…) or to cognis-sso://done?result=…
POST /api/auth/sso/finish             → session or native tokens, as after a password
POST /api/auth/sso/<id>/link          → {authorization_url}; session, password and second factor
POST /api/auth/sso/link/finish        → the account's identities
GET  /api/auth/sso/links              → the account's identities
DELETE /api/auth/sso/<id>/link        → unlink; signs the account out everywhere
DELETE /api/v1/admin/users/<email>/sso/<id> → the same, by an administrator
```

1. `start` seals the attempt (provider, `state`, `nonce`, PKCE verifier, return
   path, and for linking the account and its `auth_version`) into the cookie
   `__Host-cognis-sso` (`Secure`, `HttpOnly`, `SameSite=Lax`, path `/`, no
   domain, 10 minutes), so a sibling domain cannot plant an attempt in somebody's
   browser. It is encrypted and authenticated with a key derived from the Cognis
   secrets key. Nothing is stored before somebody is signed in, and any replica
   can finish. `COGNIS_PUBLIC_BASE_URL` must be `https` while providers are
   configured; only a loopback address may use `http` (cookie `cognis-sso`).
2. `callback` compares `state` with the cookie before anything else, takes the
   code out of the address into a sealed step (2 minutes) and sends the browser
   to the web app. Nothing reaches the provider for a response this browser did
   not ask for. A code too long for a browser cookie ends the sign-in as
   `unavailable` instead of losing the cookie. The code is PKCE-bound, so a copy
   in an access log cannot be redeemed without the sealed verifier.
3. The web app posts `finish` from the public address (`Origin` must be
   `COGNIS_PUBLIC_BASE_URL`), which exchanges the code, resolves the account and
   issues the session in one transaction, through the same
   `issue_authenticated_session` as a password sign-in. A session cookie is never
   set for another website.

Callbacks and finishes are limited to 20 a minute for one client address and
replica, because each costs the provider a token request.

**Native apps.** The macOS companion cannot keep the browser's cookie, and
providers such as Google refuse embedded web views. It signs in in a system web
authentication session (`ASWebAuthenticationSession`): `start?client=native`
carries the S256 challenge of a secret that only the app (or its web page) keeps,
and the callback ends the session at `cognis-sso://done?result=<sealed>` instead
of the web app. Only that session receives the custom scheme. `finish` with
`{result, secret}` opens the result only when the secret matches the challenge:
with `mode=browser` the app's web view gets a browser session (its `Origin` is
the server's), with `mode=native` the recording uploader gets native tokens.

**Accounts.** `user_sso_identities` links one identity `(issuer, subject)` to
one user, and a user to at most one identity per configured provider.

1. A linked identity signs in to its user. The email is not looked at again, so
   a changed or reassigned address at the provider moves nobody.
2. Otherwise the provider must vouch for the address now, not only once at
   sign-up: `oidc`/`gitlab` `email_verified` (or `TRUST_EMAIL=true`); Google
   `email_verified` for Gmail addresses and Workspace accounts (`hd`) only;
   GitHub the verified primary address; Entra ID every address of a single
   configured tenant, and on the shared authorities only with the optional claim
   `xms_edov` (any tenant's administrator can set the plain `email` claim, and a
   personal account's address was confirmed once). Such identities still sign in
   once their owner linked them.
3. A user with that address (case ignored unless that is ambiguous) is linked
   only when the account has **no password**: an administrator created it for
   single sign-on. An account with a password is refused (`password_account`),
   because linking it would get past its own second factor; its owner links an
   identity in Settings after the password and the account's second factor.
   Under `security.mfa_policy=required` the account must have one first
   (`mfa_enrollment_required`).
4. Without such a user, an account (role `user`, no password) is created only
   for an email domain listed in `security.sso_auto_provision_domains`.
5. Disabled accounts and the `system` user never sign in this way.

The account is locked (`lock_user`) and the link read again before the session
commits, so an unlink, a disable or a new password that commits first wins. Two
first sign-ins of one identity are decided by the unique constraints; the loser
resolves again. Linking by the owner checks the account's `auth_version` from
the start of the attempt, so a new password, signing out everywhere or unlinking
in between ends it. An identity linked to another account is refused
(`identity_taken`). Unlinking signs the account out everywhere. The owner cannot
remove the only way into an account without a password; an administrator can,
and the next sign-in by verified address links it again, so ending somebody's
access means disabling the account.

**Second factor.** The provider owns it. Single sign-on does not ask for the
Cognis TOTP, also not under `security.mfa_policy=required`, which applies to
password sign-ins. An account without a password cannot change a password or
enroll TOTP until an administrator sets a password.

**Errors.** `finish` and the link routes answer `{error: {code, message}}`:
`not_found`, `unavailable` (502), `provider_denied`, `cancelled`, `expired`
(409), `email_missing`, `email_unverified`, `not_provisioned`,
`password_account`, `account_disabled` (403), `identity_conflict`,
`identity_taken`, `already_linked`, `last_sign_in_method` (409), `rate_limited`
(429). Failures are logged with the provider, code and a content-free reason,
never with codes, tokens or claims. Administrator diagnostics list each
provider's last fetch outcome (`config.sso_providers`).

**Trust.** Whoever administers a configured provider can sign in to the
accounts linked to it and to every account without a password whose address it
vouches for. Configure providers you trust with that.

### JWT Token Structure

User session token (used for Cognis API and UI):
```json
{
  "sub": "filip@pytloun.cz",
  "name": "Filip Pytloun",
  "role": "admin",
  "aud": ["cognis"],
  "iss": "cognis",
  "iat": 1711500000,
  "exp": 1711503600
}
```

The `sub` claim is the user's email — this is the user_id everywhere in the
ecosystem (Cognis DB, Mnemory X-User-Id, Intaris user_id).

### Service Authentication (Controller → Mnemory/Intaris)

The controller authenticates to Mnemory and Intaris using **JWT with
audience claims**. No API keys between services.

Service JWT (issued per-request or short-lived batch):
```json
{
  "sub": "filip@pytloun.cz",
  "agent_id": "aria",
  "aow": "owner@example.com",
  "aud": ["mnemory", "intaris"],
  "iss": "cognis",
  "exp": 1711503600
}
```

The `aud` (audience) claim prevents confused-deputy attacks. Each service
checks that its name is in the audience list.

The `aow` (agent-owner) claim is optional. It is present only when the
acting user (`sub`) is **not** the agent owner — i.e., a shared-agent
turn. When omitted, consumers MUST treat it as equal to `sub`. This
claim carries the `(user, owner)` distinction that Mnemory uses to
key memories and that Intaris will eventually use for owner-scoped
policies. See [28-agent-sharing.md](28-agent-sharing.md).

JWT validation is a Phase 0 prerequisite for both Mnemory (M1) and Intaris
(I5). Both services accept JWT alongside API keys for backward compatibility
with standalone usage.

**Key distribution:**
- **Local deployment**: Cognis writes public key to
  `~/.cognis/keys/public.pem`. Mnemory and Intaris read it via file path
  (`MNEMORY_JWT_PUBLIC_KEY`, `INTARIS_JWT_PUBLIC_KEY`).
- **Production deployment**: Cognis serves JWKS at
  `GET /.well-known/jwks.json`. Services validate via URL
  (`MNEMORY_JWKS_URL`, `INTARIS_JWKS_URL`).

**Executors do NOT receive service tokens.** They communicate only with the
controller via WebSocket. The controller proxies all Mnemory/Intaris calls.

### Executor Authentication

Executors authenticate to the controller with a short-lived token:
```json
{
  "sub": "executor",
  "executor_id": "exec_abc",
  "iss": "cognis",
  "exp": 1711500300
}
```

This token only authorizes WebSocket connection to the controller. The
executor has no credentials for any other service.

### JWT Key Management

Algorithm: **ES256** (ECDSA P-256).

Keys are auto-generated on first start and stored in `COGNIS_DATA_DIR/keys/`:
- `private.pem` — used by Cognis to sign JWTs
- `public.pem` — distributed to Mnemory/Intaris for validation

For production: provide your own keys via `COGNIS_JWT_PRIVATE_KEY_PATH`
and `COGNIS_JWT_PUBLIC_KEY_PATH` environment variables.

JWKS endpoint for remote validation:
```
GET /.well-known/jwks.json → {keys: [{kty, crv, kid, x, y}]}
```

Key rotation: include `kid` (key ID) in tokens. Serve multiple keys in JWKS.
Old keys remain for validation until all tokens expire.

### Mnemory/Intaris JWT Validation (Phase 0 Prerequisite)

Both services add JWT validation middleware (backward-compatible with API
keys):

```python
class CognisJWTValidator:
    """Accepts JWT or falls back to API key for backward compatibility."""

    def __init__(self, public_key_path: str | None, jwks_url: str | None):
        # Load from file (local) or JWKS URL (production)
        ...

    def validate(self, request) -> AuthContext:
        token = extract_bearer(request)
        try:
            claims = jwt.decode(token, self.public_key,
                                algorithms=["ES256"], issuer="cognis",
                                audience=self.expected_audience)
            return AuthContext(user_email=claims["sub"],
                               agent_id=claims.get("agent_id"))
        except jwt.InvalidTokenError:
            return self._validate_api_key(request)  # Fallback
```

### First-Start Bootstrap

On first start, if the `users` table is empty:

1. Controller detects no users exist.
2. Generates a one-time setup token (cryptographically random, URL-safe).
3. Prints to stdout:
   ```
   Cognis started on http://localhost:8080

   No users found. Complete setup at:
     http://localhost:8080/setup?token=<random_token>
   This link expires in 15 minutes.
   ```
4. `GET /setup?token=<token>` serves a setup page (create admin user:
   email, name, password).
5. `POST /api/setup` with the token creates the first admin user.
6. After the first user is created, the setup endpoint returns 404
   permanently. The token is invalidated.

**CLI fallback** (headless / missed the URL):
```bash
cognis-controller admin create-user admin@example.com --name "Admin"
# Prompts for password interactively
```

The `cognis-controller admin` commands access the database directly (not the API).
They require local filesystem access to the Cognis data directory.

**Container / CI seeding**:
```bash
COGNIS_INITIAL_ADMIN_EMAIL=admin@example.com \
COGNIS_INITIAL_ADMIN_PASSWORD=... \
uvx cognis-controller
```
Creates the admin user on startup if the users table is empty. Clears the
password from memory after use.

### Cross-Service UI Access

Cognis users can access Intaris and Mnemory UIs directly using their
Cognis JWT. Two supported patterns:

**Direct links with token exchange** (local / simple deployments):
1. Cognis UI provides "View in Intaris" / "View in Mnemory" links.
2. Cognis issues a short-lived, single-use exchange token:
   `POST /api/v1/auth/exchange-token` → `{token, target, expires_in}`
3. Link opens target UI with the exchange token as a query parameter.
4. Target service exchanges the token for a session (validates JWT
   signature, creates local session cookie).
5. Token is single-use and expires in 60 seconds.

**Reverse proxy / ingress** (production deployments):
```
cognis.example.com/          → Cognis UI + API
cognis.example.com/intaris/  → Intaris UI + API (proxied)
cognis.example.com/mnemory/  → Mnemory UI + API (proxied)
```
Single domain, shared JWT cookie. Handled by nginx, Traefik, or
Kubernetes Ingress — not by Cognis itself. This is an infrastructure
concern, documented in [11-deployment.md](11-deployment.md).

## Authorization

### User Roles

```python
class UserRole(str, Enum):
    ADMIN = "admin"      # System-level authority (see below)
    USER = "user"        # Own agents, own conversations
    VIEWER = "viewer"    # Read-only
    SERVICE = "service"  # API access, no UI
```

#### Admin authority

The `admin` role confers **system-level** authority, not peer-level
authority over other users' resources. Admins can:

- Manage users (`/api/v1/admin/users/*`, CLI `admin` commands).
- Configure LLM providers, model routing, executors (global), system
  settings, MCP servers, and skills shipped with the install.
- Manage system agents and their overrides.
- Read system-level audit log and reconcile endpoints.
- Approve break-glass recovery via direct DB access (CLI).

Admins **cannot** — purely on the basis of their role — read or act
on another user's:

- Agents, agent configuration, or agent bindings
- Conversations, sessions, tasks, schedules
- Personal memories (Mnemory records with `user == the other user`)
- Secrets
- API keys

An admin may gain access to another user's agent only through the
same mechanism as any other user: an explicit `agent_grants` share
by that agent's owner. This rule is called out explicitly because
many SaaS products ship a super-admin bypass; Cognis does not. See
[28-agent-sharing.md](28-agent-sharing.md) for the full access
matrix.

Break-glass (legitimate cross-user operations for support or legal
response) is performed via direct DB / CLI access by an operator,
which is traceable and distinct from an in-app role.

### User Management

Admins can manage users via the REST API (`/api/v1/admin/users/*`) or CLI
(`cognis-controller admin` commands). The Users table includes:

- `is_active` — soft delete flag; disabled users cannot log in or use API
- `last_login_at` — updated on each successful login
- `disabled_at` / `disabled_by` — audit trail for soft deletes

**Soft delete (disable):** Sets `is_active=false`. The user's data remains
intact. The middleware checks `is_active` on every authenticated request
(JWT, API key, cookie) and returns `403 Account disabled` for inactive users.

**Hard delete:** Cascades to all user-owned resources in Cognis DB
(conversations, sessions, agents, tasks, workflows, schedules, secrets,
API keys, executors, skills). Does NOT cascade to Mnemory/Intaris.

**Safety guards:** Cannot delete/disable yourself. Cannot demote, disable,
or delete the last admin user.

**Self-service:** Users can update their own display name, username, bio, avatar,
discoverability, listing and short handle via `PATCH /api/auth/me`. A locked username returns 409. Password changes use the existing
`POST /api/auth/change-password` endpoint.

### Resource Authorization

All data is scoped by the authenticated user's email.

```sql
SELECT * FROM conversations WHERE user_email = ? AND conversation_id = ?;
```

Agent-scoped routes use `check_agent_access(required=...)` rather
than a raw `owner_email == caller` filter. Access is granted by:

- ownership (`agent.owner_email == caller`), or
- an active `use` grant for the caller in `agent_grants`.

Admin role is **not** a third path. See the *Admin authority*
subsection above and [28-agent-sharing.md](28-agent-sharing.md) for
the full matrix.

The runtime carries two identities per turn:

- **acting user** (JWT `sub`) — who triggered the turn
- **agent owner** (`agent.owner_email`, propagated via `aow` claim
  and `X-Agent-Owner` header when different from `sub`)

Mnemory keys records by both dimensions, so:

- the agent's identity/core memories always resolve to the owner's
  namespace regardless of caller,
- the caller's episodic memory on the shared agent is scoped to the
  caller,
- no caller's personal memory outside the agent context leaks into
  the agent's namespace, and
- the owner's personal memory never leaks to grantees.

The controller enforces this by setting `X-Agent-Id` and
`X-Agent-Owner` on every Mnemory/Intaris call and by emitting the
optional `aow` claim when it differs from `sub`.

## Multi-Tenancy

Since the controller is the sole client for Mnemory/Intaris:
- User identity flows from the authenticated JWT through the controller
- Controller sets correct headers on all service calls
- No cross-tenant data access is possible
- Executors have no direct service access

## Secrets Management

### Scope Hierarchy

Resolution order (most specific wins):
1. Agent-scoped: `WHERE user_email=? AND agent_id=? AND name=?`
2. User-scoped: `WHERE user_email=? AND agent_id IS NULL AND name=?`
3. Global: `WHERE scope='global' AND name=?`

### Encrypted Storage

```python
class EncryptedDBSecrets(SecretsProvider):
    """AES-256-GCM encrypted secrets in DB."""

    def _encrypt(self, plaintext: str) -> bytes:
        nonce = os.urandom(12)
        cipher = AESGCM(self.key)
        return nonce + cipher.encrypt(nonce, plaintext.encode(), None)

    def _decrypt(self, data: bytes) -> str:
        nonce, ciphertext = data[:12], data[12:]
        return AESGCM(self.key).decrypt(nonce, ciphertext, None).decode()
```

### Secret Injection

Secrets are resolved by the controller at executor spawn time:

```python
async def resolve_for_execution(self, agent, user_email) -> dict[str, str]:
    """Resolve secrets for agent's allowed_secrets list."""
    instance_owned = is_shared_owner_email(agent.owner_email) and not agent.is_system
    resolved = {}
    for name in agent.permissions.allowed_secrets:
        resolved[name] = await self.get_secret(
            name, user_email, agent.agent_id, include_system=instance_owned
        )
    return resolved
```

System secrets (scope `system`, owner `SYSTEM_USER_EMAIL`) belong to the instance.
`get_secret` reads them for the instance itself and, with `include_system`, for
configuration the instance owns: shared providers, shared MCP servers
(`resolve_server_reference`), shared channels and agents owned by the instance. A user's
configuration reads only the user's agent, user and global scopes; when the name exists
only as a system secret, `get_secret` raises `SystemSecretNotAvailable`, whose message
names the secret and never holds a value. The owner of each feature decides
`include_system` once; the only exception is an active administrator's personal LLM
provider (`LiteLLMProvider._get_owned_secret`).

Passed in `ExecutorConfig.secrets` for MCP server authentication. The
executor uses them only for local MCP connections — never for Mnemory/Intaris.

**For remote executors (Docker/K8s)**: secrets are in ExecutorConfig which
travels over the WebSocket. For production, consider using pull-based secret
injection (executor pulls from Vault/KMS using a short-lived token) instead
of push. This is a Phase 2 concern.

### Secret References in Config

```yaml
mcp_servers:
  - name: "github"
    env:
      GITHUB_TOKEN: "${secret:github_token}"  # Resolved at spawn time
```

## Non-Bypassable Safety

Certain tool categories always go through Intaris regardless of agent
permissions:

```yaml
security:
  non_bypassable_tools:
    - "shell"
    - "bash"
    - "write_file"
    - "delete_file"
    - "*/create_*"
    - "*/delete_*"
```

See [06-tool-system.md](06-tool-system.md) for details.

## Agent Identity

### Current (MVP)

Agents identified by `agent_id` (string slug), scoped per user. Used in:
- Mnemory: `X-Agent-Id` header for memory scoping
- Intaris: `X-Agent-Id` header for session tracking
- JWT claims for service tokens

### Future: Cryptographic Identity (Phase 3)

```python
class AgentIdentity(BaseModel):
    agent_id: str
    did: str | None = None           # did:web:cognis.example.com:agents:aria
    public_key: str | None = None
    key_algorithm: str = "Ed25519"
    credentials: list[VerifiableCredential] = []
```

See [08-federation.md](08-federation.md).

## API Security

- **Rate limiting**: per user and per agent
- **Input validation**: Pydantic models, max string lengths
- **CORS**: configured allowlist
- **WebSocket auth**: first-message authentication (not query params)
- **Login rate limiting**: prevent brute force

## Audit Trail

Two complementary audit mechanisms:

1. **Cognis audit_log table**: system-level events (auth, agent CRUD, config)
2. **Intaris event store**: session-level events (messages, tool calls, evaluations)

| Event | Where |
|-------|-------|
| User login/logout | Cognis audit_log |
| Agent create/update/delete | Cognis audit_log |
| Secret access (name only) | Cognis audit_log |
| User message | Intaris events |
| Assistant response | Intaris events |
| Tool call + evaluation | Intaris events |
| Delegation lifecycle | Intaris events |
| Compaction | Intaris events |

## Threat Model

| Threat | Mitigation |
|--------|-----------|
| User impersonation | JWT with short TTL, ES256 |
| Reassigned or spoofed email at an identity provider | Accounts bind to `(issuer, sub)`; a first link needs a verified address and an account without a password |
| Single sign-on getting past an account's second factor | Accounts with a password are linked only by their owner after the password and TOTP |
| Forged, replayed or mixed-up single sign-on response | `state`, `nonce` and PKCE sealed in a browser cookie, per-provider redirect URIs, `iss` check, ID token signature and audience checks; native results bound to the app's secret |
| Cross-tenant access | User-scoped queries, controller-mediated service calls |
| Secret exfiltration | Encrypted at rest, executor gets only allowed secrets |
| Prompt injection via tools | Intaris evaluates, non-bypassable for destructive tools |
| Executor escape | Containerized execution (Phase 2), no direct service access |
| Token replay | Short TTL, audience binding |
| Malicious agent behavior | Intaris behavioral analysis |
| Controller compromise | Single point — standard server hardening applies |
