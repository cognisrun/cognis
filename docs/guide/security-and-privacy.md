# Security and Privacy

Cognis is designed around explicit boundaries: the controller decides, executors do, Mnemory stores memory, and Intaris records/evaluates session activity. This separation makes security easier to reason about, but the final privacy properties still depend on how you configure model providers, tools, MCP servers, channels, and executors.

## Data ownership

| Data | Owner | Notes |
|---|---|---|
| Users, agents, projects, tasks, workflows, settings | Cognis | Stored in the Cognis database |
| Secrets and credentials metadata | Cognis | Encrypted at rest when secret values are stored |
| Session content and tool-call audit | Intaris | Durable conversation/session event store |
| Long-term memories | Mnemory | Recall and remember data |
| Tool runtime state | Executor | Browser profiles, workspaces, caches, local files |

Cognis does not intentionally duplicate Mnemory or Intaris durable state into its own database.

## Secrets and credential references

Secrets are encrypted at rest using the Cognis secrets key. Credential and secret values are not placed directly into LLM prompts.

Instead, Cognis uses reference-style values such as `value_ref` identifiers. The model can see that a credential reference exists when a workflow needs it, but not the raw value. The executor resolves the reference only when an authorized tool actually needs the value at execution time.

In the browser, a credential that names a site is entered only on that site. See [Where the browser enters a credential](tools-and-skills.md#where-the-browser-enters-a-credential).

This gives agents enough information to complete a task without leaking API keys, passwords, browser storage state, or token values into prompt text.

## Password login and TOTP MFA

The `security.mfa_policy` system setting accepts `optional` or `required`.
The default is `optional`.

- With `optional`, users without a factor can sign in with a password.
- Enrolled users must always supply a TOTP or one-time recovery code.
- With `required`, the first password login forces TOTP enrollment before Cognis creates a session.

The policy applies to the next password login. Existing browser and native
sessions remain valid. A normal refresh of an existing session does not become
a new MFA prompt.

Cognis supports standard 6-digit, 30-second, SHA-1 TOTP authenticator apps.
The enrollment QR code is rendered locally. Save the recovery codes when Cognis
shows them because each code is shown once and works once.

An optional-policy user can disable MFA from Account Settings. Disabling MFA or
regenerating recovery codes requires the current password and a current TOTP or
recovery code. Required-policy users cannot disable MFA.

If a user loses all factors, run this local command on the controller host:

```bash
cognis-controller admin reset-mfa user@example.com
```

This command removes the factor and revokes the user's browser and native
sessions. Under the required policy, the next password login forces enrollment.
There is no remote administrator bypass.

WebAuthn and passkeys are intentionally deferred. The challenge responses
include a method discriminator so a future release can add another method
without changing the password-login contract.

## Signing in with your home Cognis

Some people have an account on two Cognis instances: at home, and here because they
work with somebody here. They can link the two once and then sign in here with
**Sign in with your home Cognis** instead of the password they have here.

An administrator here has to add the home instance to the
[trusted instances](settings.md#federation) first. Then:

1. Open **Settings → Account** here and choose **Link your home Cognis**.
2. Enter your handle there, such as `@karel@k.example.org`, your password here, and an
   authentication code if you use one here.
3. Your home Cognis opens and names the instance that asks. Sign in there if you have
   to, and choose **Continue**.

To sign in, choose **Sign in with your home Cognis**, enter your handle or the address
of your home Cognis, and continue there. Your home Cognis asks every time.

- It replaces only your password here. If your account has MFA, or
  `security.mfa_policy` is `required`, Cognis still asks for the code here.
- It never creates an account and never picks one by email or username. Your role and
  everything else stay as they are, and your password keeps working.
- Your home Cognis tells the other one your handle and nothing else. From the first
  time on, your username there can no longer change.
- **Unlink** in **Settings → Account** ends it at once, also when your home Cognis does
  not answer. It signs you out everywhere here.
- An administrator sees the linked handle in **Settings → Users** and can unlink it, but
  cannot link one.
- API keys, agents and the native apps cannot link, unlink or sign in this way. In the
  apps, use your password.

What to know before you trust an instance or link an account:

- Whoever runs your home Cognis can sign in to your account here. Protect the account
  with MFA here if that matters.
- A new password does not remove the link. If somebody had access to your account, look
  at **Home Cognis** in **Settings → Account** as well as at your API keys.
- When an administrator stops trusting or blocks the home instance, the next sign-in
  fails, also one that is under way. People who are signed in already stay signed in.

A failed sign-in always gives the same message after about eight seconds. It does not
say whether the instance is trusted, whether it answered, or whether an account is
linked. Administrators find the reason in the log (`A sign-in with a home instance
failed`).

## Single sign-on

An operator can let people sign in with Google, Microsoft, GitHub, GitLab or a
company identity provider; the [deployment guide](deployment.md#single-sign-on)
has the setup.

- **Accounts without a password** (created by an administrator for single sign-on)
  sign in with any configured provider that confirms their address. The first
  sign-in links the provider account; after that only the link counts, so a
  changed or reassigned address at the provider moves nobody to another account.
- **Accounts with a password** are never linked by address, because that would
  get past their own MFA. Link a provider in **Settings → Account → Single
  sign-on** after entering your password and, if your account has MFA, your
  authentication code. With `security.mfa_policy=required` the account needs MFA
  before it can link one. Afterwards either way signs you in, and your password
  and MFA keep working as before.
- A provider vouches for an address only where it is authoritative: Google for
  Gmail and Workspace accounts, Microsoft for the configured tenant (or with
  `xms_edov`). Other accounts there sign in after their owner linked them.
- The provider owns the second factor: after single sign-on Cognis does not ask
  for its own code, also not under `security.mfa_policy=required`. If your
  account has MFA here, link only providers that protect your account as well.
- Nobody gets an account by signing in unless an administrator lists their email
  domain in `security.sso_auto_provision_domains`. Such accounts get the role
  `user`.
- **Unlink** signs you out everywhere. You cannot unlink the only way into an
  account without a password; an administrator can, but the account links again
  at its next sign-in. To end somebody's access, disable the account.
- Signing out ends the Cognis session, not the one at the provider.
- Whoever administers a provider can sign in to the accounts it vouches for.

In the macOS app the providers open in a system sign-in window, which knows your
sign-ins from Safari. Link providers in a browser.

Cognis keeps no provider tokens. It reads who signed in once and logs failed
sign-ins with a reason code only.

## What the LLM can still see

The LLM receives the prompt, user-visible conversation context, tool schemas, selected memory/context, and tool results that Cognis intentionally exposes for the turn. It should not receive raw secrets, but it may receive content returned by tools, web pages, files, or MCP servers.

Privacy therefore depends on:

- which inference provider you choose
- whether inference runs from the controller or through an executor
- what memories and conversation history are relevant to the turn
- which tools and MCP servers are enabled
- what external web pages, files, or APIs return

If you need stronger privacy, use a trusted self-hosted or local inference provider and keep sensitive tools on executors you control.

## Controller and executor boundary

The controller owns orchestration and policy. Executors run tools. This matters because tool execution often touches sensitive local resources: files, browsers, credentials, shells, private networks, and MCP servers.

Use remote WebSocket executors when:

- tools need to run near a private network
- browser identity should stay on a user-controlled machine
- you want cloud-hosted orchestration without cloud-hosted tool state
- you want disposable cloud workers for stateless tasks

For shared deployments, disable in-process and subprocess executors and use only WebSocket executors.

The official controller image and a plain `pip install cognis-controller` do not
contain the executor package. They cannot execute host tools, and persisted
local executor rows remain unavailable until a compatible
`cognis-executor[full]` process is installed and connected. Treat a sidecar or
external executor as the security boundary that owns shells, files, browsers,
credentials, and local network access.

## Guardrails and approvals

When the Intaris guardrails backend is selected, Intaris evaluates tool calls,
records session activity, and can escalate sensitive actions for human approval.
Broad tool permission is not a substitute for guardrail evaluation.

Approvals are important for:

- destructive filesystem or shell actions
- credential use
- external communication
- browser actions that submit forms or mutate remote state
- skill or tool mutations

### When to turn guardrails on

Decide for each agent. Guardrails check what an agent is about to do, often with a
model, so they add cost and waiting time to its work. They are worth it when someone
other than you can influence what the agent does.

**Turn them on** for an agent that:

- deals with the outside world: writes to other people, answers in a channel, or
  publishes and orders things for you
- handles untrusted input: incoming mail, web pages, or issues and files from
  strangers

**You can usually leave them off** for:

- a coding agent that works in your own repositories
- an agent that has little contact with the outside, such as one that works only with
  your own notes and data
- an agent with its own executor, when nothing on that machine is private or hard to
  replace

When an agent fits both lists, keep guardrails on. A coding agent that picks up public
issues reads untrusted input.

With guardrails off, Cognis runs the agent's tool calls without asking you, including
destructive ones. Only the tools you deny are refused, and the agent still needs your
approval to change its own settings. Something else has to contain a mistake:

- **Its own executor.** Use a container, a virtual machine or a separate computer,
  connected as a WebSocket executor. Keep personal files and signed-in browser profiles
  off it, and limit which networks it can reach. In-process and subprocess executors
  run on the Cognis host and do not isolate the agent.
- **Few tools.** Assign only what the job needs and set the rest to **Deny**. Tools set
  to **Evaluate** run without a check.
- **Narrow credentials.** Give it a token for one repository rather than your whole
  account, without the right to push to the main branch or deploy.
- **A way back.** Keep its work in version control, keep backups, and review changes
  before they are merged or released.

An executor of its own limits the damage on that machine. It does not limit what the
agent can do elsewhere with its credentials, MCP servers and network access. If you
cannot limit those, turn guardrails on.

Session events and the tool audit are recorded either way, so you can see afterwards
what the agent did.

### The Rules evaluation

**Rules** is an Intaris evaluation that decides most calls with fixed rules instead of
a model, so it costs nothing per call and gives the same answer every time. Choose it
in the agent's **Guardrails** card, together with a **Preset**:

- **Cautious**: reads and edits in the workspace run; commands, package installs and
  network access ask you first.
- **Balanced** (default): workspace work, builds and tests, and web reads run; sending
  things and changes outside the workspace ask you first.
- **Autonomous**: on an isolated executor almost everything runs; on a personal
  machine, changes outside the workspace still ask you first.

Some calls are always denied, whatever the preset, and neither you, the Judge nor the
agent's maximum outcome can allow them: force pushes and pushes to protected
branches, credential stores (SSH keys, cloud credentials, keychains, browser
profiles), Git hooks and Git settings other than `user.name` and `user.email`, the
agent's own permission files, anything piped into a shell or interpreter, recursive
deletes of `/`, the home directory or system folders, and changes to the audit trail.
Shell commands are judged part by part, so `git status; curl … | sh` is denied as a
whole.

The preset asks "is this an isolated executor?". Only a Cognis administrator answers
that: set `isolation` (`kubernetes_pod`, `container`, `host` or `unknown`) in the
executor's configuration, for example by asking an agent with `manage_executors`.
Until then every executor counts as a personal machine, and owners who are not
administrators cannot change the value. Each executor also reports what it detects
about itself (override it with `COGNIS_EXECUTOR_ISOLATION` on the executor); that
report is a hint for the administrator and never decides what Rules allows.

Once the agent has seen text written by someone else (web pages, MCP servers, stored
documents and uploads, other chats, messages from people other than you, results of
sub-agents, tasks and background commands), Rules treats the rest of the chat as
exposed, also after a restart or compaction: sending, writing outside the workspace,
running scripts and network access ask you first. Replies to you stay allowed: a
channel message to you in the Cognis app or to a channel address you paired with
your account does not ask.

Written allow and deny policies of a task or schedule do not decide calls under
Rules. They are shown to you and guide the Judge, which reviews the calls that the
rules would otherwise ask you about. When **Approvals** is **Unattended**, the Judge
decides those calls from your messages in the session; when you are present it is
not used and the call waits for you. An unattended session also has a limit on how
many things it may send and delete (Cautious 5 and 20, Balanced 20 and 100,
Autonomous 50 and 500); further sends or deletes are denied.

When an unattended session denies a call, your inbox gets a notice naming the
task or conversation, the tool and the rule. It never shows the call's arguments.
Repeated denials of the same rule in the same session count as one notice.
**Fix it** asks your main assistant to look into that task and rule.

### Guardrails, analytics, and cost

The agent's guardrails backend and **Session analytics** toggle are independent:
Intaris/On enables preventive evaluation and retrospective monitoring;
Intaris/Off keeps preventive evaluation without analytics; None/On keeps
retrospective monitoring without ordinary preventive evaluation; None/Off disables
both kinds of optional Intaris LLM work on the normal Cognis path. Neither switch
disables durable event recording or tool audit.

It helps to distinguish three levels:

- **L1: recording and per-action evaluation.** Recording preserves the session's
  activity and audit trail. Evaluation is a separate policy operation, potentially
  involving inference. With Intaris guardrails on, turning analytics off does not
  turn evaluation off.
- **L2: session-window analysis.** Analytics summarize and assess windows within a
  session, including its compaction lifecycle. Repeated windows can process
  substantial context over a long session. These are retrospective operations,
  not permission checks for the action currently executing.
- **L3: cross-session behavioral profiles.** Analytics aggregate evidence across
  sessions to identify recurring behavior. This provides monitoring context,
  not a preventive authorization decision.

Evaluation cost follows evaluation activity; L2 cost follows eligible session
windows and compaction, and L3 cost follows behavioral-profile analysis cadence.
Actual tokens and cost depend on the configured models, context sizes, and
service scheduling. Enabling analytics is not a single fixed-cost request.
Disabling it prevents subsequent eligible analytics work without deleting existing
history or earlier results. Sessions use their effective analytics eligibility;
changing a toggle is not retroactive erasure.

With **None** and analytics **Off**, the normal Cognis path makes no Intaris
guardrail/analytics LLM calls. Storage and audit still operate. Cognis's own
conversation titles use `auxiliary_generation` separately; agent inference,
other auxiliary jobs, and optional vector-search embeddings can also have costs.
Do not interpret this combination as zero total inference or infrastructure cost.

Choose guardrails by what the agent deals with (see "When to turn guardrails on" above), and
analytics separately: turn them on for an agent whose behavior you want to review over
time. Delegation inherits
the parent's effective configuration; managed conversations use the target's
configuration even for a same-agent target. Cognis does not automatically toggle
existing agents.

**None is not an authorization bypass.** Tools you deny, access checks and ownership
stay in force. Calling Intaris directly, including `evaluate`, does not grant tool
access or override Cognis authorization, ownership, or approval requirements.

#### Without session analytics

New agents start with guardrails on and session analytics off. Existing agents keep
their setting, and an agent stored without a value keeps analytics on.

Without analytics, an agent's new sessions have:

- no Intaris summary in the session details, and nothing for conversation search to
  match in summaries; search by intention and reasoning still works
- no assessment of a finished stretch of work, so no warning about a session that
  drifted from its task
- no behavior profile across sessions, so a slow pattern that looks harmless in each
  single session is not reported, and the reviewer of risky actions does not see
  earlier warnings about the agent

Guardrail checks, approvals, session history, the tool audit, chat titles and context
compaction do not depend on analytics. If you turn analytics on later, sessions that
ran without it may stay without a summary.

## Channel pairing

External channel senders should be verified before they can talk to an agent. Cognis supports pairing flows where a remote sender receives a short-lived code and redeems it in the UI.

Use pairing for public or semi-public channel accounts so unknown senders cannot immediately drive agent behavior.

## Browser privacy

Browser automation runs on executors. Persistent browser profiles can contain cookies, local storage, and site identity. Treat executor homes that store browser profiles as sensitive.

Use ephemeral browser sessions for throwaway browsing. Use persistent local profiles when you need continuity or when a site blocks fresh automated contexts.

## Operational recommendations

- Use `wss://` for remote executors.
- Keep executor tokens secret and rotate them if exposed.
- Disable local executor modes in shared deployments.
- Keep `COGNIS_SECRETS_KEY_PATH` backed up and access-restricted.
- Limit executor tool groups to what agents actually need.
- Review MCP servers before attaching them to executors or agents.
- Prefer pairing for external channel senders.
- Choose inference providers according to the sensitivity of your data.

## Privacy disclaimer

Cognis can avoid sending raw secrets to LLMs and can keep tool execution on your own executors, but it cannot make an external inference provider private. If prompts, memories, tool results, or web/file content are sent to a third-party model API, that provider's data handling policy applies.
