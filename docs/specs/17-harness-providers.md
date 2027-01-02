# Harness Providers

A harness provider lets a vendor's own agent harness (Claude Code, Codex) own the
model conversation of a Cognis session, while Cognis keeps everything else. This
document is normative for that contract. It replaces the earlier agent-runtime
specifications (17, 18 and 19), which were never implemented.

## Terms

| Term | Meaning |
|---|---|
| Harness | Claude Code (`claude_code`) or Codex (`codex_cli`). The name is the provider preset |
| Session executor | The executor that hosts a session's harness process. It may also run agent tools |
| Harness session | One harness process and its transcript, bound to one Cognis session |
| Exchange | One model response, from the new input to the end of the answer |
| Anchor | The ID of the last response the harness wrote in this session |
| Delta | All Cognis messages after the anchor |

## Ownership

| Concern | Owner |
|---|---|
| Context size, caching, thinking, compaction | Harness |
| Identity, system prompt, memory, skills, project instructions, trust marking | Cognis |
| Tool selection, Intaris, approvals, execution, output limits, artifacts | Cognis |
| Retry, fallback, usage booking, account limits | Cognis inference recovery |
| Canonical history | Intaris |
| Native transcript | A rebuildable cache, never authoritative |
| Workflow completion | Cognis; a harness that stops has not completed a step |

Harness tools stay disabled. The harness only offers the tools Cognis sends and
Cognis runs every call. Harness-native execution is out of scope.

## Position in the code

The agent loop calls `stream_generate` with the full Cognis transcript, as for any
provider. The harness service sits below that call and derives the delta. The loop
knows only two things about it: the provider owns its context, and a response can
report a native compaction.

| Part | Owner |
|---|---|
| Wire models | `packages/common/.../providers/llm/harness_contracts.py` |
| Exchange, delta, recovery | `cognis/providers/llm/harness/service.py` |
| Session rows and transcript parts | `cognis/providers/llm/harness/sessions.py` |
| Tool names and arguments per harness | `cognis/providers/llm/harness/dialect.py` |
| Session host, limits, epochs | `packages/executor/.../executor/harness/host.py` |
| Installation | `packages/executor/.../executor/harness/install.py` |
| Adapters | `packages/executor/.../executor/harness/claude.py`, `codex.py` |
| Context ownership and rotation after native compaction | `cognis/core/agent_loop.py` |

An adapter implements: open (new, or from a transcript, with messages to add),
exchange, compact, interrupt, close. Everything else is shared.

## Executor selection

- The location is always `executor`. Any other location is rejected by
  `validate_provider`.
- The selector is the usual `executor_id` or `executor_labels`, on an active
  executor that negotiated `harness-v1`. An executor that announces
  `harness_without_local_inference` at `executor.ready` needs no local inference,
  which controls local models only. One that does not announce it still needs
  local inference on.
- Agent tools and MCP servers do not affect eligibility. The harness runs as the
  executor's user, so the credential is available on that executor like the
  executor's own credentials; use your own executor for a personal subscription.
- A personal provider may use shared executors and its owner's own private ones. A
  shared provider may use only shared executors (`executor_not_shared`), so the
  instance's credential does not land on one user's machine. Another user's private
  executor is never eligible (`executor_not_available`, which tells nothing else).
  Every exchange checks this against the provider's current owner.
- The executor of a live session is preferred. If it is gone, another eligible one
  resumes from the stored transcript.
- `harness_capacity`, `harness_installing` and `harness_not_installed` try the next
  eligible executor. Only when none is left does the exchange fail, before any
  provider request, with a category that lets a fallback model serve.

The agent's active tool executor is a preference for executor-routed inference, not
a requirement. A provider's own selector always decides.

## Session row

`harness_sessions` holds metadata only: harness session ID, Cognis session,
conversation, user, provider, harness, model, native session ID and version,
credential fingerprint, configuration fingerprint, anchor, epoch, revision, executor, the
ordered transcript part names with sizes, and timestamps. A row of a `/v1` caller (API
session, below) has `api:<uuid>` instead of a Cognis session, no conversation, and also
the caller's API token ID, the client's session header, and two history fingerprints.
No prompts, messages or credentials.

- **Epoch.** Opening or taking over a session increments the epoch with a
  compare-and-set. Every later write requires the current epoch. The host remembers
  the highest epoch per session, refuses lower ones with `harness_stale_epoch`, and
  ends an older session when a newer epoch arrives.
- **Revision.** Counts changes of anchor and parts, so a second commit from an outdated
  record of the same epoch is refused as well.
- **Parts.** Compressed objects in artifact storage under an internal namespace that
  is not part of the Library. A part is written first, then the row commits its name
  together with the new anchor. A part without a row entry is garbage.
- **Configuration fingerprint.** A digest of the model, system prompt, tools and output
  schema the transcript was produced with, written with each commit. Effort and limits
  are not part of it.
- **Lifetime.** Rows and parts go with the conversation, the user, the provider, and
  after 30 days without use. The Cognis session is no foreign key, because API sessions
  have none: the invariant reconciler removes a chat row whose session is gone, and
  other leftovers.

Losing a row or a part costs a rebuild from the Intaris history, never data.

## Exchange

1. The service loads the row. It is usable when provider, credential fingerprint,
   harness, configuration fingerprint and major transcript version match, and the anchor
   is found in the Cognis messages. Otherwise the anchor is empty and the delta is the
   whole transcript.
2. It sends the delta. If the row names a connected executor, it first asks without a
   transcript. On `harness_session_missing` it uploads the stored parts and repeats.
   Both happen before any provider request.
3. The host decides how the delta enters the session:
   - Results for all open calls, plus notices and user text: delivered to the live
     process.
   - Only user text and notices: a new prompt.
   - Anything else (messages by another model, a settled call in a restored session):
     the messages are added to the native transcript and the process resumes.
4. Text, thinking and tool calls stream as usual; the agent loop appends argument
   pieces exactly. A call whose arguments have other names in the harness passes its
   ID and name at once and its arguments whole, translated, when the answer ends;
   each of its pieces still passes on with empty arguments, so the idle watchdog sees
   the call progress. Transcript entries stream as `harness_event`.
5. **Write barrier.** The executor sends the terminal chunk only after all entries up
   to this response were streamed. The service stores them and commits the anchor
   before it passes the terminal chunk on. The loop runs tools only after that, so a
   crash can always be resumed with the call in place.
6. The loop records the anchor on the assistant message and its Intaris event
   (`harness_response_id`), content-free, like `served_by`.

The barrier protects the transcript, not the answer, which is already paid for. If the
harness does not hand over its entries in time (`transcript_complete` is false), or
storing fails for another reason than a stale epoch, the row is invalidated and the
answer is delivered; the next exchange rebuilds from Intaris. A stale epoch fails the
exchange.

A resumed turn must not contain an assistant message that nobody wrote. Claude Code
adds "No response requested." when a session ends in a tool result and gets a normal
prompt, so its adapter resumes the interrupted turn instead.

Codex has no transcript file here. Its threads stay in memory; the transcript is the list
of Responses items, encrypted reasoning included, that the adapter injects into a new
thread. The prompt cache key of Codex is the ID of the thread and cannot be set, so the
first request after a reopen or a fork may miss the prompt cache.

Claude Code places its own cache markers. Left alone it writes them for one hour on a
subscription and for five minutes with an API key. For Claude Code, `HarnessConfig.prompt_cache_ttl`
sets the lifetime for the whole process (`CLAUDE_CODE_PROMPT_CACHE_TTL`) by Cognis's
rule (`harness_session_cache_ttl`): one hour for a primary agent's conversation, five
minutes for children, tasks, workflow steps and one-shot requests. The cache lifetimes in
a model's settings are for the markers Cognis places and do not apply. `/v1` sessions keep
Claude Code's default, and Codex gets no lifetime, because a changed config reopens a live
process. The physical connection to the executor drops the field unless the executor
announced `harness_prompt_cache_ttl` at `executor.ready`, and a forwarded request keeps it
only when the owning controller negotiated the bridge capability `harness_cache_ttl_v1`
(it applies that filter); an older executor keeps Claude Code's default.

A reopened process resumes its own transcript with the same system prompt, tools and
history bytes, so its first request reads the cache the previous process wrote while it
lasts. A new session from Intaris history (changed model, system prompt, tools or account,
or a stored transcript that is missing or unusable) sends a different history rendering
and cannot reuse that cache.

## Failures

| Event | Behaviour |
|---|---|
| Provider error | Harness retries off, so 401, 429 and 5xx mean one provider request. Claude Code repeats a 400 without its beta features. Codex sends a second request, which is dropped, when the model itself says that it is not done. The live session is closed and nothing of the exchange is committed, so the failed prompt is not in the transcript. Cognis recovery decides |
| Stop | Interrupt, close, commit nothing. What Cognis kept of the partial answer enters the next delta. Usage that the executor reported is still booked (see Usage) |
| Session executor lost | Resume elsewhere from the row |
| Controller lost | Normal turn recovery. The next owner takes a new epoch; the host ends the old exchange |
| Tool interrupted | Cognis settles the call as today; its result is part of the delta |
| Long approval | An idle session with open calls may be closed. The result arrives in a later delta |
| Fallback model answers | The harness session stays at its anchor. Returning adds the foreign messages and keeps cache and thinking |
| Credential or provider changes | New session from the Intaris history. A transcript never moves between accounts |
| Context overflow reported by the harness | The row is discarded, Cognis compacts from Intaris and starts a new session |

Exchanges are never replayed after the provider request may have been sent, except by
the existing recovery loop under its attempt budget.

## Usage

The executor observes the answer. What a harness spends beside it, its own compaction, is
reported in a usage event with an ID, and the controller books each ID once. A stopped or
broken stream may not deliver the event, so the `llm.cancel` reply repeats every usage event
of the exchange, also of one that has ended. An executor that is lost takes what it did not
deliver with it. Claude Code tells the tokens of its own compaction only with its totals at
the end of a turn, so they are unknown when a turn is stopped or cut before that.

A harness also reports the limit windows of its account (Claude Code's `rate_limit_event`:
status, window, utilization, reset). Claude Code sends one only when the state of a limit
changes. The provider's usage (5-hour and weekly windows) comes from the OAuth usage
endpoint, read with the provider's token (source `claude_code_subscription_usage`), when
the token the provider resolves is the signed-in one and its sign-in record shows
`user:profile` granted; the provider monitor keeps that observation for its interval, and
its health stays the harness check. A pasted `claude setup-token` token, an older sign-in,
an endpoint that refuses (401/403) or fails, or a report without any window falls back,
without a failure, to the last report of each window (source
`claude_code_rate_limit_events`). That is kept in Redis, one hash per
provider and credential fingerprint, so every replica reads the same windows, also after a
restart, and a late report of an earlier credential never touches the current one's; without
Redis it stays in the replica's memory. Claude Code does not age its reports: a window or
reached limit whose reset has passed is not shown, and the report still counts as a current
answer, so the provider monitor replaces an observed limit. Recording never fails a request.

## Context and compaction

`ModelInfo.context_owner` is `harness` for these providers, otherwise `cognis`. For
`harness` the projection owner returns the transcript unchanged and never asks for
compaction; that covers the selected model, the check after tools, and candidates.
Fallback models with `cognis` keep the normal rule. Evidence they already projected stays
a placeholder when a harness reads that history for the first time: the decision is part
of the canonical history, the original stays readable with `read_tool_output`, and the
full evidence could exceed the harness's window.

The harness compacts by its own rule within the window the request's `HarnessConfig`
names in `context_window`: the model's catalog window, lowered by the agent's or runtime
profile's context window limit as in the Cognis prompt budget (`effective_context_window`).
The limit travels in that existing field, so executors of every version apply it. Claude
Code 2.1.358 takes the window as `CLAUDE_CODE_AUTO_COMPACT_WINDOW` and
`CLAUDE_CODE_MAX_CONTEXT_TOKENS` and compacts when the reported prompt and output reach
the window less its output reserve (the output limit, at most 20,000) and 13,000 tokens.
It takes no auto-compact window under 100,000; for a smaller window the executor sets
100,000 and `CLAUDE_AUTOCOMPACT_PCT_OVERRIDE` to the window's share of it, which Claude
Code applies to the window less the output reserve (64,000 compacts at 51,200). An older
executor raises such a window to 100,000 (compaction at 67,000). Codex compacts at 90% of
the window (see below). Without a limit a 1M Claude window compacts at 967,000, as before.
The window is part of the configuration but not of `config_fingerprint`: a session whose
limit changes is reopened from its transcript at its next exchange, with the new window.

A native compaction is reported once per occurrence with its summary. At the end of
the turn the loop rotates the Intaris session with that summary and the events since
the start of the step in which it happened, through the existing rotation and its fences,
and binds the row to the new Cognis session. The harness may already have summarised the
input of that step. Its calls and results are kept verbatim all the same, so that a call
is never separated from its result and the newest evidence stays exact.

`/compact` and the renewal of idle chats keep the existing compaction strategy. Only
their summary request differs: the harness compacts and returns its summary. The
strategy still chooses the preserved tail, publishes the notices and rotates.

The anchor survives both cases, because the preserved events contain the last answer.
When they do not, the summary event carries the anchor. The delta starts after the last
message that carries it, so nothing the harness has summarised is sent again.

The anchor marks what the harness has seen. A requested compaction whose delta is not
empty (a turn stopped after a saved tool result or before its answer) also summarises
that input, and Codex and Claude Code drop the calls of such results from their
history. The harness then answers with a new anchor that no Cognis message carries, so
the next exchange starts a new session from the compacted Cognis history instead of
sending the delta again.

`after_compaction` carries loaded skills, open todos and current policy back into the
harness. The service limits it to 200,000 characters: policy and todos always fit, then
the newest skills; a skill that does not fit is named with the hint to load it again.

### Between the loop and the harness service

Messages carry the anchor as `harness_response_id`: on the assistant message, on the
compaction summary when only the summary still has it, and on the last input message
after an empty response. The key never leaves the service. An empty response has no event,
so its anchor is lost when the turn ends, and a compaction before the first answer of a
harness has none; in both cases the next exchange rebuilds the session.

The first system message is the system prompt. A compaction summary is history, not
prompt: for a harness it is a system message of its own after the prompt. With a valid
anchor it lies before the delta and is not sent, because the harness has its own
summary; a rebuilt session gets it as its first notice.

Codex cannot add `after_compaction` before the first request after its own compaction. So
its adapter starts the compaction, at 90% of the context window by its own estimate, and
adds the state before it asks for the answer. If Codex still reaches its hard limit of
95% first, the adapter stops it and compacts itself; the request Codex may have sent is
lost. After a compaction the conversation is what Codex would keep, the last 20,000
tokens of user text and the summary. The adapter continues with it in a new thread, so
that the live session and a reopened one are always the same.

`stream_generate` takes `cognis_harness_after_compaction` (messages) and
`cognis_harness_compact` (a summary request, whose summary is also streamed as text).
Both mark a request that belongs to the live session; handoffs and other one-shot
requests of the same Cognis session send neither. The final chunk carries
`harness: {response_id, compactions, epoch}`; `compactions` lists the summaries of this
exchange, `epoch` is the one the exchange claimed. `rebind_harness_session(old, new)` on the LLM provider moves the row after a
rotation. For other providers these arguments are never sent and the chunk key is absent.

## Forks

A forked child has a copy of the source history, including the recorded anchors. When
the source row's current anchor is in the child's messages, the child starts from the
source transcript under a new native session, which keeps the cache. When the source has
moved on, the child is built from the Intaris history. The source session is never
changed or taken over.

## Prompt and notices

- The harness's own system prompt is replaced by the Cognis prompt. One added sentence
  says that the environment block and file paths of the harness describe the session
  host, not the place where tools run.
- Working directory: a fixed neutral path. Memory files, bundled skills, git help,
  attribution, tool search, update checks and telemetry are off.
- Notices use the harness's own channel. Claude Code cuts hook text above 10,000
  characters, so longer notices are marked blocks of the user message. For Codex they are
  developer messages of any length.
- Thinking blocks are bound to the system prompt, tools and earlier messages they were
  produced with. Anthropic rejects a request that sends them back after any of these
  changed ("bound to a different conversation"); dropping all earlier thinking is
  valid, dropping some is not, and Claude Code does not retry without thinking on a
  direct API connection. So a change of model, system prompt, tools or output schema
  starts a new session from the Cognis history (configuration fingerprint), for Codex
  too. A change of effort or output limit reopens the session from its transcript. A
  fork starts from its source's transcript only under the same fingerprint.

## Tool dialect

The dialect renames tools and arguments in both directions, for definitions, history
and calls. The loop, Intaris and the UI only see Cognis names.

| Claude Code | Cognis |
|---|---|
| `Bash` | `bash`, plus `workdir` and `target_executor` |
| `Read`, `Edit`, `Write`, `Glob` | `read`, `edit`, `write`, `glob` |
| `Grep` | `grep`, with file type, multiline and result limit |

All other tools keep their Cognis names. A name collision is an error at open, not a
silent rename. Codex receives Cognis names. Harness output limits are set above the
Cognis limit, so only Cognis shortens output.

### Limits of Codex

- Tools are dynamic tools of the app-server, an experimental part of its protocol. The
  version is pinned. Tool names that start with `mcp__` are refused.
- Codex forwards only some JSON schema keywords and shortens schemas above 5,000 bytes.
  The adapter adds what would be lost to the descriptions: a keyword such as `maximum` to
  its own property, a large schema to the tool.
- It has no setting for an output limit, so `max_output_tokens` is ignored.
- A tool result carries no error flag, because the Responses API has none.
- It adds `client_metadata` with random installation, session and turn IDs, and for known
  models `text.verbosity: low`. Newer models get the tools as an input item in the
  namespace `functions`, without parallel calls. It scales images down for models it does
  not know.

## Credentials

- `api_key`: a provider secret, as for other providers.
- `subscription_token`: for Claude Code the token `claude setup-token` creates, stored in
  the secret `auth_config.secret_name` names (`claude_code_token_<provider_id>` when the
  provider is saved without one). The form creates it with the Claude subscription sign-in
  (the `oauth/anthropic` routes): `expires_in` of one year in the code exchange, as
  `claude setup-token` does, and the scopes `user:inference` and `user:profile`
  (`CLAUDE_CODE_TOKEN_SCOPES`; setup-token asks only for the first, the second lets the
  token read the OAuth usage endpoint). No refresh token comes back and Cognis never
  refreshes it; a token that expires within 30 days, or whose grant lists scopes without
  `user:inference`, is refused and not stored, so an earlier token stays. Whether Claude
  issues a one-year token for both scopes is decided by Anthropic at each sign-in. A started sign-in (`llm_oauth_claude_code_pending_<id>`)
  remembers the secret it will write; completion refuses when the provider points
  elsewhere by then. A record next to the token (`llm_oauth_claude_code_signin_<id>`, in
  the same owner scope) holds the expiry, a digest of the token and what the token
  response granted (`granted_scopes`, `expires_in`), so the status reports
  `authorized` or `token_expired` only while the stored token is the signed-in one; a
  token pasted by hand stays possible and sign-out leaves it alone. A sign-in never writes
  into another sign-in's own secrets (`llm_oauth_*`). For Codex it is the ChatGPT
  access token of the existing sign-in, which the controller refreshes. The controller
  sends a token that is valid for the whole exchange, and a fingerprint of the account and
  not of the token. A new token with the same fingerprint reopens the session from its own
  transcript. A token rejected during an exchange fails it with `authentication`.
- With a ChatGPT token Codex also requests the model list and, from `chatgpt.com`, the
  routing of the account. Neither contains content.
- The credential is sent with each open and lives only in the environment or, for a
  ChatGPT token, the memory of the harness process. It is never written to disk, logged, or part of a fingerprint in
  clear text.
- Providers can be personal or shared, and several can exist. The form recommends one
  per user and shows a note when sharing is on.

## Requests without a Cognis session

Titles and evaluators send a complete history and expect one answer. They use an
ephemeral exchange: a new session with the whole history as delta, no row and no stored
transcript, closed after the answer.

A request belongs to a Cognis session only when the agent loop sends
`cognis_harness_after_compaction`, even as an empty list. A session ID alone does not
make it one, because `/v1` clients and evaluators have one too. Titles and evaluators
of a harness conversation therefore never touch its live session.

An ephemeral exchange costs about 0.15 s on a configured host and 0.4 s with a new
process (pinned Claude Code, scripted endpoint), so a harness provider can serve the
`cognis/fast` grade for background roles; see
[Model grades](model-grades.md#background-roles-on-a-harness).

### API sessions

A `/v1/chat/completions` request to a harness model belongs to an API session of its
caller: the authenticated user, the API token or companion token if there is one, the
provider, harness, credential fingerprint and configuration fingerprint. Sessions are
never shared between callers. The route passes the caller as `cognis_harness_api_scope`;
no other path sets it, and requests to other models ignore it.

- **System prompt.** The leading `system` and `developer` messages, joined, are the
  system prompt. Later ones become notices, as Cognis notices do in chats.
- **Continuation.** A request continues a session when the history before its last
  assistant message is exactly what the session has seen, and that message is the answer
  the session returned. The row keeps a fingerprint of the normalised history up to and
  including the last request (roles, text, tool calls with IDs and arguments, tool
  results; no reasoning fields), and a fingerprint of the answer as the client received
  it (text plus tool calls under the client's names). Both are indexed for lookup. The
  matching answer then carries the row's anchor, so the delta is what follows it, as in a
  chat: tool results of that answer are delivered to the live process.
- **Client session header.** `x-session-id`, `x-opencode-session` or
  `x-session-affinity` is stored and narrows the lookup. It is never proof.
- **Taking.** A request takes the row with a compare-and-set that clears both
  fingerprints and increments the epoch. Of two requests from the same point exactly one
  takes it; the other starts a new session. The commit writes the new fingerprints
  together with the anchor.
- **Everything else** (no matching row, a retry of an answered request, an edited or
  replaced history, a changed system prompt or tools, a lost row) starts a new API
  session from the whole history. The old row stays for its own continuation. A request
  whose transcript was not stored leaves its row without fingerprints, so the next
  request starts a new session.
- **Lifetime.** As other rows: 30 days without use, the user and the provider. Idle
  processes close as usual; the transcript stays stored and is restored on another
  executor when needed.
- Usage is booked to the caller, as for every `/v1` request.

Tool calls are returned to the caller under the names it offered; it runs its own tools
and sends their results with the next request.

| Option | Behaviour |
|---|---|
| `max_tokens`, `max_completion_tokens` | `HarnessConfig.max_output_tokens` |
| `reasoning_effort` | `HarnessConfig.effort` |
| `response_format` with `json_schema` | `HarnessConfig.output_schema` |
| `response_format` with `json_object` | One added sentence in the system prompt |
| `tool_choice` `auto`; `none` | Default; no tools are offered |
| `temperature`, `top_p`, `seed`, penalties | Dropped, as for other reasoning models |
| Forced `tool_choice`, `stop`, `parallel_tool_calls: false`, audio or file input | Rejected before dispatch as a request error that names the option |

A route skips a harness target that would have to reject the request, like any other
incompatible candidate.

## Installation

Enabling a provider asks every selected executor to install its harness
(`harness.prepare`); an executor that connects later is asked then. Version and
SHA-256 per platform are pinned in the executor release. The download is streamed to
the executor data directory, verified, and published by rename; a failed one leaves
nothing behind. The previous version stays until its last session closes.

`harness_runtime.auto_install: false` stops all downloads, and a configured path uses
an existing installation. An executor without such a provider downloads nothing. No
Cognis image contains a harness.

## Limits

`max_sessions` counts live processes. A new session may close the least recently used
one that is not answering; its transcript is stored. Idle sessions close after
`idle_seconds`. The session of a delegated or internal child closes as soon as the child's
turn ends (`close_harness_session(session_id, epoch)` on the LLM provider, best effort) with
the epoch of the child's last exchange, so a runner that another one replaced leaves the
newer exchange alone; a follow-up resumes from the stored transcript. When every session is answering, a new one waits in line up to 30 seconds
for the next free slot; then the controller tries the next executor, and only then refuses.

## Acceptance

Every row of the failure table and every rule under Exchange, Context and Credentials
has an automated test. Tests run the real harness binary against a scripted model on
loopback and never call a paid model. Tests that need the binary are skipped, visibly,
where it is not installed.
