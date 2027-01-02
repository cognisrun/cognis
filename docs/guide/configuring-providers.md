# Configuring Providers

Providers tell Cognis which model backends are available for chat, routing, classification, and workflow execution.

## Where provider settings live

Open `Settings` and use the providers and routing sections.

Provider configuration is stored in the Cognis database. All provider settings are managed through structured UI forms.

## Who may use the controller's environment

The environment of the Cognis controller belongs to the instance. Only a **shared
system provider**, which only administrators can create and change, may use it: an
environment variable selected as the auth mode, the vendor key such as
`OPENAI_API_KEY` that applies when a provider has no auth configuration, and the AWS
identity of the controller for Bedrock.

A **personal provider** brings its own key, also when its owner is an administrator:

- Store the key as a credential and select **Credential store** in the provider. The
  credential must be your own. Only an administrator's personal provider can also read a
  secret with the scope `system`.
- Select **No key** for a compatible endpoint or proxy that needs none.
- Saving the environment mode is refused, and a stored personal provider that still has
  it is refused before any request. Changing a shared provider to a personal one
  follows the same rule.
- Personal Bedrock providers must run on an executor.
- LiteLLM vendors that may sign in with an identity of the controller, such as Azure and
  Vertex AI, are refused. Use their OpenAI-compatible endpoint, or a shared provider.
- A personal provider on the controller never takes its endpoint from the controller's
  settings (such as `OPENAI_BASE_URL` or `OPENROUTER_API_BASE`). OpenAI, Anthropic and
  the presets with a known endpoint use the vendor's public endpoint; Ollama,
  OpenAI-compatible, LiteLLM proxy and custom configurations need their own base URL.
  On an executor, the executor's own settings apply.
- A shared provider may name a variable as `os.environ/NAME` in its configuration. On
  the controller, the controller's variable is used. On an executor, the executor's
  variable is used, and it must hold the complete API base (for example ending in `/v1`
  for an OpenAI-compatible server), because Cognis cannot adjust a value it does not
  see. That needs an executor of this release, which announces it when it connects; an
  older executor gets the reference unchanged, as before, and its LiteLLM does not
  resolve a reference in an endpoint. Claude Code and Codex providers are the exception:
  their sessions take the endpoint and key as given, so the controller's variable is
  used. Personal providers cannot use such references.
- A ChatGPT or Claude subscription sign-in is used only for chat through its own
  connection. Embeddings, speech, images and other requests on such a personal provider
  are refused; use a provider with its own stored key for them.
- Users who cannot manage a shared provider see its configuration without extra header
  values, environment variable names, secret names and credentials or query strings in
  URLs. Administrators see all of it.

Known limit: the OpenAI SDK still adds the `OpenAI-Organization` and `OpenAI-Project`
headers from the controller's `OPENAI_ORGANIZATION`, `OPENAI_ORG_ID` and
`OPENAI_PROJECT_ID` to chat and speech requests of personal OpenAI providers. These
identify the instance's OpenAI account but grant no access; leave them unset on an
instance that must not disclose them.

Known limit: a personal Anthropic provider without a base URL uses
`https://api.anthropic.com`, to which LiteLLM appends the Messages path. If the
controller sets `LITELLM_ANTHROPIC_DISABLE_URL_SUFFIX=true`, LiteLLM does not append
it, and such providers on the LiteLLM protocol fail. They send nothing elsewhere; use the
native Anthropic protocol for them, or leave the variable unset.

## OpenAI-compatible base URLs and model names

OpenAI-compatible, OpenAI API and LiteLLM-proxy providers accept either a service
root or an API base ending in `/v1`, with optional trailing slash. For example,
`https://api.groq.com/openai` and `https://api.groq.com/openai/v1` resolve to the
same API base. Discovery, provider checks, chat, embeddings and audio use that
same normalization; `/v1` is never appended twice. Proxy management metadata
(`/model/info`) stays at the service root. Native Anthropic, Ollama and
subscription-provider URL contracts are unchanged.

For compatible/proxy providers, model IDs are the literal names advertised by
the upstream service. Keep vendor namespaces such as `openai/gpt-oss-20b`.
Do not add a LiteLLM transport prefix yourself: Cognis adds it separately.

## Supported presets

To check publicly documented Claude and GPT model changes from a Cognis
checkout without provider credentials, see the
[model-support preflight](model-support-preflight.md). This is a repository
maintenance check, not a test of account-specific model access.

The UI includes guided forms for:

- **OpenAI** for direct OpenAI API access
- **OpenAI Compatible** for APIs that follow the OpenAI chat format
- **Anthropic** for direct Anthropic API access
- **Ollama** for local Ollama deployments
- **LiteLLM Proxy** for a LiteLLM proxy that performs routing upstream
- **Groq**, **OpenRouter**, and **Google Gemini** for hosted inference
- **System One (TypeSafe Jev)** for typed decisions, not chat
- **AWS Bedrock (IAM)** for AWS-managed inference with the SDK credential chain
- **ChatGPT Subscription (Codex)** for ChatGPT Pro/Max subscription access through LiteLLM's `chatgpt/` provider route
- **Claude Code** and **Codex** for the vendor's own agent program on an executor, with an API key or a subscription

For provider-specific settings not covered by the structured fields (e.g., Azure `api_version`), use the collapsible **Advanced settings** section to add key-value pairs.

## Common provider choices

### Explicit untiered aggregate-token estimates

An omitted service tier is normally unknown, not an untiered tariff. Two audited
OpenAI SDK resources can additionally carry operation-scoped evidence that the
service-tier parameter is not applicable: `embeddings.create` and
`images.generate`. This does not qualify image edits, other embedding transports,
audio, video, or arbitrary compatible API extensions.

The initial configuration surface is the owner-authorized provider API:
`POST /api/v1/llm-providers` or `PUT /api/v1/llm-providers/{provider_id}`.
Set the declaration and explicit scalar rates together on the corresponding
`config.models[]` entry. Preserve the provider's other intended configuration
when updating it. There is no new tariff editor or automatic catalog conversion.

For example, this model entry declares an **illustrative configured estimate**,
not the model's published provider price:

```json
{
  "model_id": "text-embedding-3-small",
  "model_mode": "embedding",
  "input_cost_per_mtok": 2.0,
  "untiered_tariff": {
    "version": 1,
    "scope": {
      "version": 1,
      "resource": "openai.embeddings.create",
      "abi_revision": 1
    },
    "billing_basis": "aggregate_input_tokens"
  }
}
```

For `openai.images.generate`, use `aggregate_input_output_tokens` and explicitly
configure both `input_cost_per_mtok` and `output_cost_per_mtok`. This declaration
means the scalar rates cover the reported aggregate token totals. It does **not**
model heterogeneous text/image rates, per-image/size/quality charges, audio
seconds, or video billing. Do not declare an aggregate tariff unless that
configured estimate is the intended cost basis.

The runtime independently requires the exact audited resource/ABI and absence of
unproven construction overrides. User kwargs, `extra_body`, arbitrary extensions,
provider defaults, a compatible hostname, and `tier: "standard"` cannot supply
this evidence. Missing required native usage still prevents a complete estimate.
Old null tariffs and historical unknown tiers are not converted or backfilled
into this contract. A cold price cache remains unpriced without inference-time
SQL or provider calls.
An observed image count or other media unit with no applicable rate keeps the
result partial, even when its aggregate-token subtotal is known.

The new optional fields extend strict persisted and executor payloads. Upgrade
controller, common and executor packages together before capturing this evidence;
older binaries are not supported readers of newly extended payloads. Existing
payloads without the fields retain their unknown semantics and booked costs.

### Hosted providers and System One

Select Groq, OpenRouter, Gemini, or System One in the provider form. The form
fills the endpoint and environment credential name (`GROQ_API_KEY`,
`OPENROUTER_API_KEY`, `GEMINI_API_KEY`, or `TYPESAFE_API_KEY`) for a shared
provider. A personal provider uses a stored credential, which shared providers
support too. Discover models before choosing defaults, and keep
provider model IDs intact: for example `openai/gpt-oss-20b` on Groq and
`typesafe/jev-1.13` on OpenRouter.

Gemini discovery uses header authentication and follows catalog pagination.
Gemini 2.5 uses thinking budgets; Gemini 3 uses thinking levels and cannot
disable thinking. OpenRouter uses its own reasoning controls, not the
publisher's native request fields.

Discovery classifies models by their advertised output modalities or protocol
metadata, not by a product-name prefix. OpenRouter discovery requests the full
catalog (`output_modalities=all`), including decision and embedding models;
this also applies to compatible providers using the OpenRouter endpoint.
These compatible providers can also execute typed evaluations through that
endpoint, on either the controller or an executor.

System One models return typed Choice, Score, and Noul results, not generated
text. Cognis excludes decision models from agent/chat model options. Select
`typesafe/jev-1.13` (pinned version) or `~typesafe/jev-latest` (latest alias)
for the `classifier` route or `intaris_evaluation` companion override, or access it explicitly through
the [inference API](inference-api.md). OpenRouter and direct TypeSafe providers
use the same native contract. Both controller and executor locations work;
credentials are resolved by the controller before executor dispatch.

The `classifier` route answers typed questions for tool metadata and skill-tool
selection. It supports both native decision models and chat models, including
mixed native/chat fallback targets in a named inference route. Tool permissions
and candidate validation still apply; a classification never grants access.

The separate `auxiliary_generation` route generates conversation titles and recaps,
summarizes conversations for the `summarize_conversation` tool, composes workflows, and decomposes skills into workflow steps. It requires a chat model
and inherits the default chat route when unset. If these jobs previously used
your classifier's chat model, assign that model to `auxiliary_generation`
before changing `classifier` to Jev.

`typesafe/jev-router` is a **chat router**, not a System One evaluator. It
remains available for chat. Rediscover models after upgrading to refresh the
catalog. Existing manually configured native Jev versions and aliases without
metadata remain supported; fresh protocol metadata takes precedence over this
narrow compatibility fallback. Explicit user capability restrictions remain
unchanged when imported provider metadata is refreshed.
For older imports, capability restrictions are preserved conservatively even
when the editor did not record their origin. Use the model editor's registry
reset to opt into corrected capability values.

### AWS Bedrock

Bedrock uses IAM via the AWS SDK credential chain on the selected runtime.
Set the region in the provider form, or supply the runtime's AWS region.
Optionally select a shared AWS profile. Environment credentials, shared
profiles (including previously authenticated SSO), and workload roles are
supported. Cognis does not provision IAM roles or perform SSO login.
Only shared providers can run Bedrock on the controller; a personal one must run on
an executor.

This is the same credential mechanism as S3 object storage, but S3 permissions
do **not** authorize Bedrock. Grant:

- `bedrock:ListFoundationModels` and `bedrock:ListInferenceProfiles` for discovery;
- `bedrock:InvokeModel` and `bedrock:InvokeModelWithResponseStream` on the
  permitted model/profile ARNs for generation and streaming.

Cross-region inference profiles also need permission to invoke their underlying
foundation models in the destination regions. Scope invocation policies to the
models you actually permit. Discovery lists on-demand foundation models and
active inference profiles; provisioned-throughput ARNs can be added manually.
Catalog connectivity is read-only; the provider's generation test invokes the
configured model and may incur cost.

### Claude Code and Codex

These providers run Claude Code or Codex on an executor and keep a session per
chat. Cognis still runs every tool, so guardrails and permissions stay the same.
The form offers **Codex** once a connected executor supports it.

1. Prepare an executor. It does not need local inference, which is only for
   local models, unless it has not been updated yet. It may also run agent tools and MCP servers. A personal
   provider can use your own private executor or a shared one; a shared provider can use only shared executors. The harness runs as
   the executor's user, so the credential is available on that executor like the
   executor's own credentials; use your own executor for a personal subscription.
2. Create the provider in **Settings → Providers** and select that executor, by
   name or by labels.
3. Choose the credential:
   - Claude subscription: save the provider, then choose **Sign in with Claude**.
     Sign in on the Claude page and paste the code it shows into the form. Cognis
     asks Claude for a one-year token like `claude setup-token` does, and also for
     permission to read your account's usage. With it the dashboard and the provider
     status show your 5-hour and weekly limits. If Claude offers a token that expires
     within 30 days, Cognis refuses it, tells you its lifetime and keeps your earlier
     token.
     The form shows when the token expires; sign in again before that. You can still
     paste a token from `claude setup-token` instead, under **Use a token from
     `claude setup-token`**; such a token cannot read usage, so the limits appear only
     after Claude Code reports a change of a limit.
   - ChatGPT subscription: save the provider, then sign in from the form.
   - API key: select a saved key or choose **New**.
4. Check the default model. A new provider starts with all current models; open the
   list below the default model to edit, remove or add some, or choose **Discover**
   to add models later.

Saving the provider installs the program on every selected executor. Cognis downloads
Claude Code from Anthropic's package and Codex from OpenAI's release; their terms apply. The form
shows for each one whether it is installing, ready, or cannot be used and why,
and it updates by itself. After a failed installation choose **Try again**.
Reconnecting the executor or changing its settings also starts it again.

**Test provider** checks the executor, the installation and the start of a
session. It does not call the model, so it does not prove that the credential
works.

The program compacts its own conversation. An agent's or runtime profile's **context
window limit** applies to it as to other models: the program treats the limit as the
model's window. Claude Code compacts about 33,000 tokens below it, Codex at 90% of it.
Claude Code takes no window under 100,000: an updated executor compacts a smaller limit at
about 80% of it, an older one at about 67,000 tokens. Without a limit they use the model's whole window, so a 1M
Claude model compacts only near 967,000 tokens; set a limit to keep long sessions cheaper.
A changed limit applies from the next request of a running chat.

A shared provider uses one credential for everyone on the instance. Read the note
in the form before you share a subscription. Agents manage the same settings with
`manage_providers`; its `harness_prepare` action repeats an installation.

Configure a Claude Code or Codex provider only after every controller and every
executor that should run its sessions has this version. An older controller fails
a turn of such a provider that it happens to serve, and its tasks fail for good;
an older executor is never selected for its sessions.

### OpenAI

Use this when Cognis should call OpenAI directly. Provide the API key and a default model.

### OpenAI Compatible

Use this for vLLM, TGI, local gateways, or other services that expose an OpenAI-style API.

### Anthropic

Use this when Cognis should call Anthropic directly for chat or routing tasks.

The `protocol` setting controls transport selection:

- `auto` uses Cognis' native Anthropic Messages transport for the official
  `api.anthropic.com` endpoint and LiteLLM for custom endpoints.
- `anthropic_messages` explicitly selects the native Messages transport,
  including for a compatible custom endpoint.
- `litellm` explicitly retains the LiteLLM transport.

Claude subscription OAuth always uses the native Messages transport on the
controller; OAuth credentials are never sent to executors. API-key providers
can use the native transport on either the controller or an executor. Custom
endpoints default to LiteLLM unless native Messages compatibility is explicitly
selected.

Native strict tool schemas are emitted only for models with the
`supports_strict_tools` capability. Native tool search and `defer_loading` are
enabled only when the model advertises tool search, native search,
`defer_loading`, and `pause_turn`; otherwise Cognis falls back to controller
tool discovery. Prompt-cache controls remain capability-gated.

#### Preserved thinking

On Claude Opus 5.5, Sonnet 5.5, Haiku 5.5, Fable 5.1 and 5.2, and Mythos 5.1
and 5.2, each thinking block's signature binds the system prompt, the tools and
every earlier message. A block whose prefix changed fails Anthropic's
[prefix check](https://platform.claude.com/docs/en/build-with-claude/preserved-thinking/prefix-checks).
These models require the native Messages transport, because only it sends
signed thinking back. Cognis follows Anthropic's per-model
[thinking table](https://platform.claude.com/docs/en/build-with-claude/thinking#configuring-thinking)
and rejects unsupported settings before sending:

| Model | `disabled` thinking | Manual budget (`enabled`) | Forced tool choice |
|---|---|---|---|
| Opus 5.5, Fable 5.1/5.2, Mythos 5.1/5.2 | no | no | no |
| Sonnet 5.5 | no (`between_tools` at `high` effort or below) | no | no |
| Haiku 5.5 | at `high` effort or below | no | yes |

Forced tool choice is also rejected with a manual budget on any model.

On the native Messages transport:

- **Continuation:** empty signed thinking and redacted blocks are persisted
  unchanged. Cognis stores local prefix fingerprints with native envelopes and
  verifies the system prompt, tools, and preceding messages before replay.
  Cache annotations can change. Valid thinking, including the open tool loop's,
  is always sent back unchanged.
- **Edited history:** after a projection, compaction, or a change of tools,
  thinking whose prefix changed is left out of the outgoing request, together
  with every later block produced after it, so the blocks that are sent always
  follow the block they were produced after. Earlier thinking and reasoning
  generated against the new prefix stay. This also applies inside an open tool
  loop: Anthropic drops such a block itself (verified on Opus 5.5 and Sonnet
  5.5), so leaving it out sends the model the same input on every endpoint.
  Legacy thinking without provenance is left out the same way. These request
  projections never rewrite durable history; resets are logged with model and
  block counts, not content.
- **Safety net:** on `api.anthropic.com`, requests send the
  `thinking-binding-controls-2026-08-01` beta and, with adaptive thinking,
  `prefix_mismatch_behavior: "drop_block"`. A block the local check missed is
  dropped by Anthropic instead of failing the turn and every retry with the same
  history. Custom endpoints get neither unless the request sets `block_binding`
  itself. The response's `input_transformations` are logged as
  `Anthropic input transformations` with counts per documented type and reason
  (anything else counts as `unknown`), the Cognis `llm_request_id` and
  `attempt_id`, and Anthropic's request ID only when it has Anthropic's format;
  `prefix_binding_mismatch` entries log at WARNING because they are a Cognis bug.
- **Model and account switching:** switching models or falling back to another
  account on `api.anthropic.com` keeps every block in the request, as Anthropic
  requires. The API leaves out, without an error or a charge, what the new model
  or account cannot read, and reads it again after switching back. A switch to
  an earlier model (for example Opus 5) leaves preserved thinking out, because
  earlier models read none. Blocks from earlier models carry no prefix binding
  and stay in the request after a switch to a newer one (for example Opus 5 to
  Opus 5.5), as long as the provider and endpoint are the same.
- **Endpoint boundary:** private reasoning never crosses an endpoint, on every
  model the native transport serves, including earlier models such as Opus 5.
  Thinking produced on `api.anthropic.com` is never sent to a custom endpoint,
  and thinking produced on a custom endpoint is sent only to the same provider
  and endpoint. Legacy thinking stored without a native envelope has no
  recorded origin and is never sent. Moving a conversation between endpoints
  keeps the visible history and starts fresh reasoning.

Native-envelope corruption and incomplete tool-result groups remain errors,
rather than being repaired by discarding tool history.

#### Claude Sonnet 5.5

`claude-sonnet-5-5` is available in the bundled catalog alongside Sonnet 5.
It uses a 1M-token context window, a 128K-token output limit, and $2/$10 per
million input/output tokens. Cognis supports it through the native Messages
transport (API key on controller or executor, or subscription OAuth). The
LiteLLM compatibility transport is rejected for this model.

- **Thinking:** adaptive by default, with `low`, `medium`, `high`, `xhigh`,
  and `max` effort. `none`, native `disabled`, and manual budgets fail before
  sending. They are never mapped to `between_tools`. An explicitly supplied
  native `thinking: {"type": "between_tools"}` is accepted at `low`, `medium`,
  or `high` effort; it still allows thinking between tool calls and also binds
  the effort level.
- **Tools:** automatic or disabled tool selection only. Required or named
  tool choice fails before sending. Keep workflows that require a tool call
  on a compatible model; automatic selection is not an equivalent guarantee.

See Anthropic's [migration guide](https://platform.claude.com/docs/en/models/sonnet-5-5/migration-guide).

For a local Meridian endpoint, run Meridian on or near the executor, then create
an **Anthropic** provider with:

- **Location**: `Executor`
- **Backend**: `litellm` (the default)
- **Base URL**: the executor-reachable Meridian Anthropic-compatible URL
- **Model IDs**: add the Meridian-exposed Claude model IDs manually

Cognis still owns the agent loop, memory, Intaris guardrails, tool approval,
workflow/session state, and audit records. The executor only provides the
network-local LiteLLM inference call and tool execution boundary.

### Ollama

Use this for local models exposed through Ollama. Make sure the selected model is already installed and reachable from the Cognis host or executor.

Chat requests use Ollama's native `/api/chat` endpoint (LiteLLM's
`ollama_chat/` route), so tool calls, parallel tool calls, thinking output and
token usage come from Ollama directly. Catalog IDs stay `ollama/<name>` (or the
bare installed name); Cognis maps them to the chat route when it sends a
request, so existing provider configurations need no change. Embeddings keep
using Ollama's `/api/embed`.

Cognis reads each model's capabilities from `/api/show` on the Ollama instance
that serves it, including through an executor. A model is offered tools only
when Ollama reports the `tools` capability, and reasoning effort only when it
reports `thinking`. A saved catalog entry can switch a capability off but
cannot switch on one the installed model lacks. **Discover models** lists the
installed runtime names; an entry already saved under the `ollama/` prefix or
the bare name is matched to the same installed model rather than duplicated.

Every request sends Ollama `num_ctx` for the effective context window: the
installed model's maximum (or a Modelfile `num_ctx`), capped by the agent or
profile context-window limit. The window includes the output reserve; it is not
only the prompt budget. A smaller limit reduces the KV cache Ollama allocates.
`ollama ps` shows the loaded context.

The optional provider setting `keep_alive` (add it under the provider's
**Advanced settings**) controls how long Ollama keeps the
model loaded after a request: a duration such as `"30m"`, a number of seconds,
or `-1` to keep it loaded. When it is unset, Cognis does not send it and
Ollama's server default applies (`OLLAMA_KEEP_ALIVE`, normally five minutes).
Unloading a model also drops its KV/prefix cache, so the next request
re-processes the full prompt.

Recommended setup for small local models (for example 7–14B):

- Give the agent a lean tool profile that uses tool discovery rather than many
  direct schemas, so the system prompt and tool schemas stay small.
- Set a context-window limit of about 32–64k tokens on the agent or profile.
  The full model maximum rarely fits in local memory and slows every request.
- Set `keep_alive` if the model should stay warm between turns.

For a WebSocket executor, configure Ollama in **Settings → Executors → Local
inference**. Cognis accepts only an integer port from 1 through 65535 and
derives `http://127.0.0.1:<port>` internally. Hostnames, arbitrary URLs,
credentials, paths, queries, and redirects are not supported. Start Ollama on
the executor with the matching loopback listener, for example:

```bash
OLLAMA_HOST=127.0.0.1:22434 ollama serve
```

After saving, the executor is unavailable for local routing and model
management until the requested generation is applied and the executor
advertises the same flags and effective endpoint. The executor card reports
**Applying**, **Executor confirmed**, detected reachability, and the Ollama
version.

After an Ollama generation, Conversation Info and `/info` show the latest
provider-reported prompt/generation rates and durations plus client-measured
streaming time to first token. Cognis keeps only the latest observation for the
active session. `/benchmark quick` and `/benchmark full` are reserved explicit
commands; they currently return a clear unavailable result rather than calling
the provider outside normal accounting. Enabling them requires a bounded local
runtime benchmark operation that reports usage through the standard generation
path.

### LiteLLM Proxy

Use this when a LiteLLM proxy is already aggregating your models. Cognis treats the proxy as the provider and lets the proxy perform the final upstream routing.

The Local Compose deployment seeds a shared LiteLLM/OpenAI-compatible provider
using environment-based auth:

- `COGNIS_LOCAL_LLM_BASE_URL`
- `COGNIS_LOCAL_LLM_API_KEY`
- `COGNIS_LOCAL_CHAT_MODEL`

This repository does not resolve Cognis credential IDs in scripts. If your
running Cognis instance stores a LiteLLM credential, inject those env vars from
that credential externally before starting or seeding Local Compose. The seeded
provider stores only the env-var reference, not the API key value.

### ChatGPT Subscription (Codex)

Use this when Cognis should call LiteLLM's native ChatGPT subscription provider. This preset uses OAuth device-code authentication instead of an API key. Create the provider first, then start OAuth from the provider editor. The UI shows the verification URL and user code; after you approve in the browser, Cognis stores the resulting token cache in the encrypted secrets table.

The controller remains stateless: LiteLLM's `CHATGPT_TOKEN_DIR` file is only hydrated into a temporary directory for each model call, and refreshed tokens are written back to encrypted database storage. On PostgreSQL, Cognis serializes OAuth token hydration and refresh with a transaction-scoped advisory lock so multiple controller replicas do not refresh the same token concurrently.

#### Image preparation

Direct Codex and Anthropic-preset chat requests normalize authorized Cognis
image artifacts before sending them, for both streaming and non-streaming
generation. Anthropic images are prepared on the controller before native,
proxy, or executor dispatch; the 2048-pixel ceiling also satisfies Anthropic's
3000-pixel limit for requests containing more than 20 images. External image
URLs without Cognis artifact metadata are not fetched or normalized.
Cognis keeps originals unchanged and limits the prepared image to 2048 pixels
on its longest edge, preserving aspect ratio and applying EXIF orientation.
Supported still-image formats are JPEG, PNG, and WebP; other decodable formats
are converted to PNG, using the first frame for animations.

These are Cognis safety and transport budgets, not model capability claims:
source files are limited to 20 MiB, full decodes to 16 Mi pixels, and the total
encoded image payload to 28 MiB (including repeated references). JPEG sources
may contain up to 64 Mi pixels because the codec can downsample before full
decode. Cognis checks the reduced dimensions before allocating the decoded
pixels; other formats retain the 16 Mi-pixel source limit.
JPEG-backed MPO phone photos use the same safe decoder downsampling and are
flattened to a single JPEG primary frame; auxiliary frames are not decoded or
sent to the model.

Normalized content is reused through a bounded 64 MiB, content-hash LRU cache
on each controller provider instance. Concurrent requests share normalization,
but authorization is checked for every request. Eviction, provider recreation,
or controller restart can require normalization again; the cache is not durable
or shared between replicas. Unavailable or unsafe images are replaced with a
model-facing notice identifying the artifact and the rejection reason.

## Provider ownership

Providers can be shared or user-owned. Shared providers use the system owner, are visible to all users, and are managed by admins. User-owned providers are visible and manageable only by their owner. Admin role alone does not grant access to another user's user-owned provider.

Default provider/model routing is scoped by owner: shared defaults apply to shared/system-owned providers, while user-owned defaults apply only to that user. Explicit model lookup follows the same visibility rules and caches provider matches per owner scope, so one user's user-owned provider cannot satisfy another user's model request.

## Provider location and executor routing

Some providers can run on the controller, while others can be routed through an executor. This is useful when:

- the model endpoint is only reachable from a remote executor
- inference should stay on a user-local machine
- you want tool execution and model access to share the same remote environment

Executor-routed text providers use the executor-side LiteLLM backend. The
controller resolves provider configuration, credentials, routing, memory, and
guardrails; the selected executor performs the outbound model call from its own
network location.

The provider's executor ID or labels decide where inference runs, independently
of the executor that runs the agent's tools. When the labels match several
executors, Cognis prefers the tool executor if it can serve the request.

## Managing models

Each provider has a list of configured models with their properties, such as context window, output limits, capability flags, and pricing metadata.

### Discovering models

Click **Discover** to query the provider for available models. For LiteLLM Proxy providers, Cognis fetches enriched metadata from the proxy's `/model/info` endpoint, including context window sizes, capability flags, and pricing metadata. For other controller-side providers, models are enriched with LiteLLM's built-in model database. For executor-routed providers such as a local Meridian endpoint, add models manually because discovery runs from the controller.

Discovered models appear in a selection modal where you can choose which to add. You can also add models manually by typing a model ID.

### Editing model properties

Each configured model shows its properties, including context window, max output tokens, capabilities, and pricing metadata. Click **Edit** to override any property. User-configured overrides always take precedence over auto-detected values.

This is particularly useful when:

- the auto-detected context window is incorrect or outdated
- you want to restrict capabilities for a specific model
- you need to record custom pricing metadata for planning or documentation

### Default model

Select one configured model as the default. This is the model used when no explicit model is specified in routing or agent configuration.

## Testing a provider

Use the built-in test action before depending on a provider for chat or workflows.

The test confirms:

- model resolution
- basic credentials
- connectivity
- sanitized error details when something fails

## Model grades and plans

Agents and features ask for a grade instead of a model: `cognis/fast` for titles and
quick lookups, `cognis/standard` for everyday work and coding, `cognis/smart` for your
agents and planning, and `cognis/frontier` for the hardest problems. A plan decides
which providers fill them:

| Plan | Fast | Standard | Smart | Frontier |
|---|---|---|---|---|
| Claude subscription | Haiku | Sonnet | Opus | Fable |
| ChatGPT subscription | GPT Luna | GPT Terra | GPT Sol | GPT Astra |
| OpenRouter | a low-cost open model (gpt-oss-120b class) | Sonnet | Opus | Fable |
| Local models | the smallest local model | … by size … | | the largest |
| All providers | the best model of each grade from every provider the plan may use | | | |

The instance has grades of its own, filled from its shared providers: an
administrator picks that plan. Onboarding asks the first administrator for it after
the first provider is connected; change it later in **Settings → Routing → Model
grades → Change instance plan**, or ask your agent (`manage_routes plan_apply`).

Everyone else chooses in **Settings → Routing → Model grades → Choose my models**:

- **Use this instance's models** sets nothing up: your agents use the instance's grades.
- **Add my own subscription** fills your own grades from a provider you added yourself,
  for example Claude Code on your own computer (ask your agent: `manage_routes
  plan_apply` with `scope: user`). Only your work uses it: your chats, tasks, the
  system agents your agents start, titles, and `/v1` with your token. Nobody else ever
  runs on your subscription, and your plan never changes the instance's grades.

An instance without shared providers works too: each person adds their own. A grade
marked **Yours** is your own; the others are the instance's. Your agents use your own
grade where you have one and the instance's otherwise. A route you named like a grade
yourself (for example `smart`) stays yours until you apply a plan.

Cognis asks every provider for its models every few hours. An **Auto** grade or role
moves to new versions by itself and you get a notice. A **Pinned** one keeps its model;
Cognis offers newer versions under **Model updates** and in a notification, and moves
it only when its model is retired. **Fix it** on such a notification asks your main
assistant to decide it with you. Changing a model yourself pins it; **Use automatic**
returns it to Cognis.

System agents (explore, research, implement, architect, code review, committer) use the
grades of whoever's agent started them unless you override their model.

## Model routing

Use model routing to choose which provider/model should handle different kinds of work, such as:

- default chat
- lightweight classification
- auxiliary generation (titles, recaps, conversation summaries)
- workflow evaluation
- speech to text
- image generation
- embeddings for optional Knowledgebase indexing and retrieval

Routing lets you use a cheaper or faster model for simple tasks and keep a stronger model for heavier work. Text routes can also define a default Thinking effort for the selected model. Routes are resolved in the acting user's owner scope first and then fall back to shared/system routes when no user-owned route is configured.

The optional Knowledgebase feature is hidden/unavailable until an `embedding`
route is configured and a supported vector backend is enabled. Use an
embedding-capable provider/model for this route; Cognis does not hard-code an
embedding provider.

The `captcha_solving` route picks the vision model that solves image captchas
met by browser tools (see [Executors](executors.md#captchas)). It only accepts
chat models with image input. When it is unset, Cognis uses the
`attachment_analysis` route and then the default model. Its requests appear in
Usage as **Captcha solving**.

## Credentials and secrets

There are two different credential layers in Cognis:

- provider credentials used for model calls
- encrypted secrets used by tools and executors

Provider credentials can come either from environment variables or from Cognis-managed encrypted secrets, depending on how you choose to operate the deployment.

For example:

- `OPENAI_API_KEY` may power provider traffic
- a stored secret may be injected into a GitHub MCP server or other tool runtime

## Web tool backends

The `Settings -> Web` page configures the search and fetch backends agents
use through the `web_search`, `web_fetch`, `web_crawl`, `web_map`, and
`web_research` tools. Search and fetch each have a **priority order** of
backends (`web.search_backends`, `web.fetch_backends`).

| Backend | Search | Fetch | Notes |
| --- | --- | --- | --- |
| `browser` | Real browser on the executor querying Google, DuckDuckGo, Brave and Startpage | Playwright/Patchright headed when allowed, otherwise headless | Best search relevance and `site:` support, a few seconds slower. Needs an executor with a browser. Search use can be turned off with `web.browser_search_enabled`. |
| `searxng` | self-hosted SearXNG | — | Free and fast; user runs the SearXNG instance. |
| `brave` | api.search.brave.com | — | Paid. Search-only. |
| `tavily` | tavily.com | tavily.com | Paid. Also unlocks Tavily-native `web_crawl` / `web_map` / `web_research`. |
| `direct` | DDGS metasearch | httpx + trafilatura | Free; no API key. Last resort for search. |

The default search order is `browser`, `searxng`, `brave`, `tavily`, `direct`;
the default fetch order is `direct`, `browser`. A backend that is disabled or
not configured (no API key or SearXNG URL) is skipped, so only the *active*
backends reach the executor. `web_search` and `web_fetch` never use a backend
left out of the order, not even as a last resort; when no backend in the order
is active, they report an error. `web_crawl`, `web_map` and `web_research` still
pick their engine from the first fetch backend. Executors from before priority orders existed cannot express
this and fall back to `direct`. Change the order on `Settings -> Web` or through
`PUT /api/v1/web-config/defaults` with `search_backends`, `fetch_backends` and
`browser_search_enabled`.

**Fallback.** `web_search` tries the active backends in order and moves to the
next one when a backend fails, returns no results, or cannot run on this
executor (for example `browser` on an executor without a browser, such as the
in-process executor in the controller). The optional `timeout` (default 120 s,
maximum 300 s) covers all attempts together. When another backend follows
`browser` in the order, browser search gets at most
`web.search_browser_budget_seconds` (default 75 s) of it, so a fallback always
has time; with a short `timeout` it also leaves half the time, up to 15 s, for
the backends after it. When every backend fails, the result lists each failure. `web_fetch`
starts with the first active fetch backend and keeps the browser fallback
described below; its `timeout` also defaults to 120 s with a 300 s maximum.

**Agent choice.** With two or more active backends, `web_search` and
`web_fetch` expose an optional `backend` argument. The chosen backend runs
first and the rest of the order still serves as fallback; `backend="browser"`
on `web_fetch` skips the direct attempt. Every result reports `backend` (the
one that answered), `requested_backend`, `backends_attempted` and
`fallback_reasons` (`unavailable`, `error`, `empty`, `timeout`, `not_fixable`).

Installations that chose a single backend with the earlier
`web.search_backend` / `web.fetch_backend` settings keep it at the front of the
default order until a priority order is saved.

### Browser fallback

When the direct fetch backend hits a Cloudflare/5xx/connection error, `browser`
follows it in the fetch order, and `web.fetch_fallback_browser` is enabled (default `true`), the request is
automatically retried through the executor's browser. When such a fallback is
possible, the direct attempt gets at most `web.fetch_primary_budget_ratio`
(default 0.4) of the `timeout`, and the browser gets the rest. If
`web.browser_fetch.headed_fallback_enabled` is enabled (default `true`) and the
executor also sets `browser.headed_allowed=true`, Cognis uses headed browser fetch.
Executors without headed-session support use headless browser fetch instead. Browser
fetch navigation defaults to
`wait_until=domcontentloaded`, a 60 second navigation timeout, and a short
best-effort `networkidle` soft wait. Hard cases (Cloudflare managed challenge,
Turnstile) can still fail; HTTP error documents and short provider-generated
error pages are reported as failures rather than successful extractions.
Upgraded installations retain an explicitly stored headed-fallback choice;
new installations default it to enabled.

### Browser search

Browser search runs `web_search` in the executor's own browser, the same
Chrome that browser fetch uses, instead of calling search pages over plain
HTTP. Search engines often block plain HTTP scrapers. It works only on
executors with the browser enabled, and it runs headed when the executor allows
headed sessions.

- **Engines.** Google, DuckDuckGo (its JavaScript-free HTML page) and Startpage
  serve web searches. Google and Brave serve news searches. Image and video
  searches are not supported, so another backend handles them. By default two
  engines run at the same time. When an engine fails, the next one in the list
  starts. The result lists are merged by reciprocal-rank fusion. Duplicate URLs,
  including copies that differ only in tracking parameters, appear once.
- **Query options.** Included domains become `site:` operators joined with
  `OR`. DuckDuckGo searches only the first included domain. Excluded domains
  become `-site:` operators. Results outside the requested domains are removed.
  A time range uses each engine's own date filter.
- **Profiles.** Each user has one persistent browser profile per engine. A
  consent page, for example Google's on a new EU profile, is answered once with
  the executor's browser consent setting, and the profile keeps the answer. If
  that setting is off or excludes the engine's domain, or the page has no
  button for the configured answer, the engine is skipped. A search session
  stays open for about 15 minutes after its last search, so later searches
  only navigate. A user holds at most one search session per engine, and at
  most four search sessions in total. An engine that would need one more
  session fails with `session_limit`. When the executor's browser session
  pool is full, a search that needs a new session waits for a free slot for
  at most half of its remaining time budget, so the next engines still get
  time. It never closes other sessions. If the pool was full and the new
  session was not ready in time, that engine fails with `pool_busy`. The
  first search starts the browser and can take 20 seconds or more. Later
  searches take a few seconds.
- **Pacing and blocks.** Each result page load first passes the executor's
  browser site policy, if one covers the engine. Each engine then loads at
  most one result page every 3 seconds. A search engine can show a captcha, a
  Cloudflare challenge or a rate limit. Cognis then pauses that engine for
  about 30 minutes and uses the other engines. Result metadata lists the
  engines attempted and the ones that returned results. It gives one failure
  reason per engine: `captcha`, `rate_limited`, `consent_failed`, `timeout`,
  `pool_busy`, `session_limit`, `site_paced` (the site policy refused or
  deferred the page load), `http_error`, `redirect_failed`, `browser_error`,
  `parse_empty` (an empty result page) or `cooldown`. When at least one engine
  returned an empty result page and no engine returned results, the result is
  empty. When no engine returned a page, the search fails and lists the
  reasons.
- **Human timing.** Traffic from one browser profile should not look
  robot-driven, so its timing varies like a person's. The gap between two
  result pages from one engine is the minimum interval plus a varying extra,
  sometimes a longer pause, and never shorter than the minimum. The captcha
  pause and the session idle time vary by up to 30 percent. Each result page
  gets a short look and a light scroll before it is read, which adds about
  1 second to a search. `web.browser.human_timing` sets the intensity: `off`
  keeps exact intervals and adds no pauses, and `low`, `normal` (default) and
  `high` add less or more. The same intensity paces how browser fetch waits
  out a Cloudflare or Turnstile challenge, including the pause before the
  automatic checkbox click.
- **Settings.** These settings tune browser search and the time budgets. Change
  them on `Settings -> Web` (group "Browser search") or with
  `PUT /api/v1/settings/{key}`; values outside the range are rejected. They
  reach executors with the next runtime configuration. An executor that
  receives no value (an older controller) uses the same defaults.

  | Setting | Default | Range |
  |---|---|---|
  | `web.browser_search.engines` | `google`, `duckduckgo`, `brave`, `startpage` | known engines, in order, no duplicates |
  | `web.browser_search.parallel` | 2 | 1–4 |
  | `web.browser_search.max_sessions_per_user` | 4 | 1–8; at most one session per engine, so more than 4 has no effect |
  | `web.browser_search.session_idle_seconds` | 900 | 60–3600 |
  | `web.browser_search.min_interval_seconds` | 3 | 1–60 |
  | `web.browser_search.captcha_cooldown_seconds` | 1800 | 60–86400 |
  | `web.browser.human_timing` | `normal` | `off`, `low`, `normal`, `high` |
  | `web.search_browser_budget_seconds` | 75 | 10–300 |
  | `web.fetch_primary_budget_ratio` | 0.4 | 0.1–0.9 |

### Direct search limitations

Direct search uses explicit free DDGS engines for each search type. General web
search excludes encyclopedia-first engines. The result metadata identifies the
engines that returned results and their underlying index families.

These engines scrape public search pages. They have no availability contract.
Cognis reports provider failures instead of treating them as an empty search.
Each search has one 12-second process deadline. Cognis terminates the process
when this deadline expires.

### `web_crawl` / `web_map` / `web_research` availability

`web_crawl` and `web_map` are available on every executor (W3): when the
fetch backend is `tavily` they route to Tavily's native engines;
otherwise an in-tree DIY crawler / sitemap discovery is used. The DIY
path inherits the auto-browser-fallback so JS-heavy sites still produce
usable results.

`web_research` is **only exposed when Tavily is configured**. The free
research path is the agent loop itself: the `cognis-web-research` skill
(`Settings > Skills`) gives the agent a recipe for diversified
searches, parallel fetches, and cited synthesis. Frontier models do
this well without a special tool.

### Running your own SearXNG

cognis does not run SearXNG itself. The simplest setup uses the upstream
Docker image:

```
docker run -d --name searxng -p 8888:8080 searxng/searxng
```

Then set `web.searxng_url` to `http://localhost:8888` (or wherever your
instance is reachable from the executor). For higher-quality results
configure a curated engine list in your SearXNG instance (defaults to
Google + Bing + DuckDuckGo + Mojeek + Qwant). Public community SearXNG
instances are not recommended for agent fleets — they get rate-limited
quickly.

### Concurrency

Parallel agent calls share a per-executor concurrency controller with
configurable global / per-backend / per-host caps and per-backend qps
limits. Defaults are tuned for free-tier Brave (1 qps), generous for
direct/tavily, and bounded by the browser session pool for the browser
backend. Knobs live under `web.concurrency.*` and `web.rate_limit.*` in
`Settings > Web`.

## Troubleshooting tips

- Confirm the default model name is valid for the selected provider.
- If using Ollama or a local compatible API, verify the base URL from the Cognis host or executor.
- If a provider is routed through an executor, confirm the executor is connected and healthy.
- For ChatGPT subscription providers, complete OAuth before testing the provider and keep the Cognis secrets encryption key stable across controller replicas.
