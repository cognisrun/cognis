# Model grades, plans, discovery and model updates

A person configures the providers they have. Cognis then gives every route, system
agent and profile a suitable model, adds new models when providers publish them, and
offers or applies updates. This document is normative for that contract.

## Terms

| Term | Meaning |
|---|---|
| Model identity | Vendor, family and version of a model, independent of the provider ID format (`claude-sonnet-5-6`, `anthropic/claude-sonnet-5.6` and `us.anthropic.claude-sonnet-5-6-v1:0` are one identity) |
| Grade | `fast`, `standard`, `smart` or `frontier`: one exact identity served by an ordered list of providers that offer exactly that identity |
| Plan | A preset that fills the grades from the providers a person has |
| Selection | How a route or role is maintained: `auto` (Cognis recomputes it) or `pinned` (the person chose it) |
| Version policy | Of a grade: `latest` follows new versions of its family by itself, `pinned` gets an offer |
| Offer | A proposed update of one pinned route, role, agent or profile to a newer version |

## Owners

| Concern | Owner |
|---|---|
| Identity parsing | `cognis/providers/llm/model_identity.py` |
| Families, grades per plan, media preferences, retirements | `cognis/providers/llm/data/model_families.json` |
| Plans and grade computation (pure) | `cognis/providers/llm/model_plans.py` |
| Discovery runs, presence ledger, offering new models | `cognis/core/model_discovery.py` |
| Reconciliation of grades, auto roles, companions, latest, retirement, offers | `cognis/core/model_planner.py` |
| Offers and their notices | `cognis/core/model_offers.py` |
| HTTP | `cognis/api/routes/model_plans.py` |
| Agent tools | `manage_routes` and `manage_providers` |

## Grades are named routes

A grade is a named inference route `cognis/<grade>`. The instance's grades are routes
of the system scope; an administrator fills them with a system plan (Setup runs one
for the first administrator). A person's own grades are private routes of the same
names, filled by a personal plan from providers that person owns. Name resolution of
`cognis/*` is the pre-grades rule for every named route: the caller's scope first,
then the system's (`InferenceRouteStore.list`). A person's route named like a grade
that they created by hand (no `kind: grade` selection) is theirs and is never
rewritten until they apply a plan. Effort is not part of a grade: a role row or an
agent profile sets `cognis/<grade>` plus its effort.

### On whose behalf a request runs

Every inference names one acting owner, whose grades and providers serve it. It comes
from the request's own execution context, never from a lookup:

| Work | Acting owner |
|---|---|
| A turn of a person's agent (chat, task step, unattended step, delegated child, hook, goal, loop) | the agent's owner (`StepContext.acting_owner`), whoever talks to it |
| A turn of a system or secondary agent started by another agent's turn | the owner of the agent that started it (`StepContext.executor_agent`) |
| A shared (system) agent's own turn | the session's user |
| The title, icon and startup classifier of a conversation | the owner of its agent |
| `/v1` with a person's token | the token's person |
| Instance work without a person (discovery, maintenance, companions) | the system |

`ownership.acting_owner(user_email, agent_owner_email)` is the single rule; a guest
of a shared agent and an app contact therefore run on the agent owner's models.
Everything a turn sends uses it: the turn's requests, live and detached compaction
(`AuxiliaryInference.acting_owner`, also `/compact` and idle renewal), the handoff,
recaps, side threads, loops, the summary of another conversation, the preparation of
a message's attachments at admission (capability check and speech-to-text), the
`/model`, `/thinking` and `/fast` commands and their suggestions, attachment analysis
(`artifact_read` runs it on `models_owner`, the call's acting owner, while reading and
access stay the caller's), image generation, the image tools' model lists, and video:
a render started from a turn runs on the acting owner's video provider under their
spending policy, daily budget and concurrency limit (the job's payer,
`binding.usage_subject`; older jobs are their owner's), and video analysis runs on
their models. A detached request
over a system agent's child session finds the agent that started it from the
session's lineage. Usage follows the same rule: the turn's usage binding has the
acting owner as actor and the guest as `initiating_actor`, and a render's usage is its
payer's with the guest as initiator. Work outside a turn that the guest's conversation
starts (`/compact`, idle renewal, `/handoff`, recaps) records the conversation's
person as its initiator the same way (`usage_scope.started_by`). What is in the
guest's conversation stays the guest's: its files (requests carry `cognis_content_owner_email`, and the provider
authorizes inline attachments for it) and a video job with its sources and outputs
(`owner_email`), which only the guest reads, cancels and recovers.

Role traffic uses a person's own grade only when a plan of theirs made it
(`kind: grade`); a route they named like a grade by hand answers the names their
requests use and never takes over a role. Changing the mode of a person's own grade
replans only their grades.

### Harness rule

A provider a person owns (for example `claude_code` on their own executor) serves only
that person: the instance's grades and roles are filled only from the instance's
providers, and a personal plan only from the person's own. A second person never runs
on somebody else's subscription.

The grade identity lives in the new column `inference_routes.selection`, not in the
route config, so controllers without this feature still read every route:

```json
{"kind": "grade", "grade": "smart", "mode": "auto", "plan": "claude_subscription",
 "identity": "anthropic/claude-opus", "version": "5.6", "version_policy": "latest"}
```

`kind` is `grade` or `custom`. A missing selection means a pinned custom route.

The targets of a grade are the providers that offer the identity, subscription
harnesses first, then the remaining ones by provider ID. A grade that the plan
cannot fill takes the nearest filled grade (towards `fast` first, then upwards), so a
single model serves all four grades.

When the name of a grade is already taken by a route without a selection, that route
becomes the pinned grade and is never rewritten.

## Plans

| Plan | Providers | fast | standard | smart | frontier |
|---|---|---|---|---|---|
| `claude_subscription` | `claude_code` | haiku | sonnet | opus | fable |
| `chatgpt_subscription` | `chatgpt` | luna | terra | sol | astra |
| `openrouter` | `openrouter` | gpt-oss-120b | sonnet | opus | fable |
| `ollama` | `ollama` | smallest | middle | largest | largest |
| `mixed` | every active chat provider | catalog family order | | | |

Claude subscription OAuth is never routed through Cognis: the Claude plan uses the
`claude_code` harness only. Models whose catalog entry is `tier: limited` are not
selected automatically. Applying a plan has a dry run that returns the routes it would
write; it makes no inference call.

One function (`plan_offerings`) decides which offerings a plan may use (preset, tool
support, tier); initial choice, version updates and target rebuilding all use it, so a
subscription grade never gains a pay-per-use fallback and a second reconciliation
changes nothing.

A plan has a scope. `global` (the default; administrators) fills the instance's grades
from the shared providers. `user` fills only the caller's own grades from providers
the caller owns and writes nothing else: no system row, no other person's row. Either
is checked before anything is written: a plan the scope's providers cannot fill is
refused and leaves every grade as it is. Applying a plan never changes a pinned grade;
`mode_set` with `mode: auto` ("Use automatic", with the same scope) is the one way to
unpin it. Keeping the instance's models is the absence of a personal plan and writes
nothing.

One reconciliation pass keeps the instance's grades and system roles current, then
each person's planned grades (those with a `kind: grade` selection) from that
person's own providers, and, for every owner, the retirements and offers of what they
pinned. It runs in the discovery/reconcile worker and when an administrator applies a
plan; a personal plan runs the same grade step for its owner only
(`ModelPlanner.reconcile_in(owner=...)`). The report returned to the caller (API or
tool) holds only the changes of the requested scope; what the pass did for other
owners reaches each owner as their own notices and the controller log as owner IDs
and counts.

Every write of a route row (planner, retirement, offer acceptance, `mode_set`, the
named-route editor) goes through one compare-and-swap on owner and revision
(`route_store.write_route`, `delete_route`). A planner write that loses leaves the
other change in place and stages no notice for it.

A grade keeps the targets whose provider still offers its current version within the
plan, then moves to the newest version all of them offer; a second pass over the same
provider data changes nothing.

## Selection of roles

`model_routing.selection` is `{"mode": "auto"|"pinned", "source": ...}`. A missing
selection means pinned. A role without a row is auto.

Auto values:

| Role | Value |
|---|---|
| `default` | `cognis/smart`, effort low |
| `classifier`, `auxiliary_generation`, `audio_narrative` | `cognis/fast` |
| `evaluator` | `cognis/standard` |
| `attachment_analysis` | `cognis/standard` when every target reads images, else the best vision model |
| `image_generation`, `text_to_speech`, `speech_to_text`, `video_generation`, `embedding` | the preferred discovered model with that capability |
| `companion_lite`, `companion_smart` | `cognis/fast`, `cognis/standard`, only while companions are required |
| `companion_embedding` | the preferred embedding model of a global provider, only while companions are required |

Roles that inherit through `route_chain` (`recording_transcription`, `video_editing`,
`video_analysis`, `captcha_solving`, `intaris_*`, `mnemory_*`) keep no row. A role
without an eligible model keeps no row, and the capability counts as not configured.

Companions are required when an active non-system agent has
`memory_backend == "mnemory"`, or `guardrails_backend == "intaris"` with
`intaris_evaluation != "rules"` (`companions_required` in `model_planner.py`).

A role bound to `cognis/<grade>` resolves the grade for the acting owner: their own
grade first, then the instance's. Any other named route of a role binding keeps
resolving in the scope that configured the binding, and a concrete pinned binding is
unchanged. Companion roles serve the instance and resolve in the system scope only. A
role without any binding whose automatic value is a grade (`GRADE_ROLES` in
`model_plans.py`) uses that grade when the acting owner or the instance has it, so a
person's own grades serve their work on an instance without grades, where the
planner writes no role row. A `cognis/<grade>` name that resolves to no route (no plan
was applied yet) uses the task's role binding instead, so system agents that name a
grade work before the first plan. `/v1` with `routes/<role>` resolves and serves the
role by the same rule (`InferenceRouteStore.role`), so a global grade binding never
uses a route the caller named so by hand.

Changing a role through `bindings_update`, or a route through `named_update`, makes it
pinned. `manage_routes mode_set` and `POST /api/v1/model-routing/{role}/mode` with
`{"mode": "auto"}` make it auto again. Only the roles above can be auto; the others
inherit and return 400.

## System agents

Without an override, explore, research and committer use `cognis/fast` with effort
high, implement `cognis/standard` high, architect `cognis/smart` high and code review
`cognis/smart` medium. An override that sets a provider without a model uses that
provider's default model, as before.

Until a provider offers models and the planner has created the grade, an agent model
that names a missing grade resolves like an agent without a model: through its role
binding (`build_inference_plan`). Any other unknown `cognis/<name>` stays an error.

### Background roles on a harness

A Claude Code or Codex provider can serve `cognis/fast`, so titles, recaps and the
startup classifier may run through an ephemeral harness exchange. Measured with the
pinned Claude Code release against the scripted Anthropic endpoint on maitrea (x86_64,
8 CPUs), so the numbers exclude model latency:

| Exchange | p50 | p95 / max |
|---|---|---|
| New host and process per call (cold), 8 runs | 0.38 s | 2.6 s (first run, cold disk cache) |
| Ephemeral exchange on a configured host, 20 runs | 0.15 s | 0.28 s |
| Same with a JSON schema, 10 runs | 0.15 s | 0.25 s |
| Four in parallel | 0.20 s wall | peak RSS 503 MB for the four processes |

The overhead is far below the classifier's 10 s per call and the 15–60 s deadlines of
background callers, so the planner treats a harness like any other provider for the
fast grade. What remains is availability: a harness runs on an executor, so background
roles fail while that executor is offline. An installation that needs them without an
executor should add an API provider or a local model.

## Discovery

`ModelDiscovery` runs per provider under a lease: every 6 hours, after a provider is
created or changed, and when the digest of the bundled catalogs differs from the one
recorded for the provider. It uses the live model list where the provider has one,
merged over the bundled catalog (`codex_models.json`, the Claude catalog for
`claude_code` and Anthropic keys, the Codex catalog for `codex_cli`).

- Discovery never writes the provider's saved models (`llm_providers.config.models`).
  They are the person's, and resolving a model named without its provider reads them:
  a second provider listing the same model would otherwise make such a binding
  ambiguous or move it. A discovered model the person has not saved is offered to the
  planner through the ledger instead (`provider_model_presence.entry`, its discovered
  metadata) when the provider lists at most 40 models (subscriptions, local models,
  most direct APIs), when it is a version of a family the provider already has saved,
  or when it belongs to a family the plan catalog names. Large catalogs such as
  OpenRouter therefore offer only what the plans can use. A model that was saved once
  and is gone later was removed by the person (`saved_once`) and is not offered again.
- The planner and offers use the saved models plus these offered entries. Everything
  the planner writes names its provider (grade targets and concrete role models), and
  requests to an offered model use its ledger metadata (`get_model_info`).
- A provider-qualified reference (`provider/model`, or an explicit provider and model)
  is valid when the model is in that provider's saved models or in a current
  observation of it, so `/v1` admission, Routing saves and the named-route editor accept
  what the planner chose. Saved models decide first: a string is read as
  `provider/model` and then as a whole literal wire ID against saved models, and only
  when neither matches may the `provider/model` reading use a discovery. A model without
  its provider (a legacy binding, a bare name) resolves against saved models only, so
  `openai/gpt-oss` saved on Groq stays on Groq when a provider named `openai` lists
  `gpt-oss`. This string reading applies only where a caller names a model by string;
  a target that is already a provider and a model (a route target, `/v1` admission of
  what a route resolved to) is checked as that pair.
- A presence row's `source` (live or bundled) is set again when the model is first
  listed under a new configuration; only a live list's misses can retire it.
- A named route dispatches a target only when its provider still offers the model
  (saved, or in a current observation). The plan checks each target against the same
  provider row its candidate and account fingerprint are built from, and dispatch
  checks it again when the provider's account fingerprint has changed since
  (`LLMService._require_still_offered`; a stale target is an incompatible candidate).
  Other targets are skipped, the remaining ones serve, and the planner rebuilds the
  route on its next pass.
- An observation counts only while the provider has the configuration it was made
  under. Each row records that configuration's revision
  (`provider_model_presence.provider_revision`, `discovered_models.provider_revision`:
  a digest of the provider's config, location, backend and owner without its saved
  models and monitoring thresholds). Planning, offers, validation of provider-qualified
  references and request metadata read only observations whose revision matches
  (`current_observations`). Editing a provider's endpoint or credentials therefore
  drops what the old configuration listed at once, also when the next refresh fails.
  After a provider is saved, discovery runs first and the planner after it.
- `provider_model_presence` records first and last sighting and misses per provider
  and model. Failed runs record nothing. A subscription whose live list cannot be
  fetched fails the run (`LiveModelListUnavailable`); the bundled list is offered to
  people as a fallback (`fallback: true` from discover-models) but is never evidence
  that a model disappeared.
- Only the current holder of a provider's claim, against the provider revision it read
  before fetching, records an outcome. A run takes the claim atomically
  (`model_discovery_state.claim_token`, `claim_until`, 10 minutes) and reads the
  provider's revision in the same transaction. An absent or inactive provider
  gets no claim and no state row. The fetch gives up after 8 minutes. Completion,
  success or failure, releases the claim with an update on the token; a lost claim
  records nothing (`claim_lost`). A provider edited during the run discards the list
  (`provider_changed`) and makes a new run due at once.
- Lock order: the provider row, then its discovery state, in the claim, the completion
  and provider deletion (whose delete cascades to the state row).
- The bundled catalogs are read in a thread at startup (`ModelSetup.preload`), never on
  the event loop.

## Updates and retirement

- A grade with version policy `latest` moves to the newest version of its family that
  every one of its providers offers, and its owner gets a notice (administrators for
  the instance's grades). A person's planned grades follow their own providers only;
  when a model of one retires, the grade moves in that person's scope.
- Everything pinned to a concrete model gets an offer instead: grades with version
  policy `pinned`, custom routes, pinned role rows, agent models and profiles, and
  system agent overrides. An offer exists only when every provider of the subject
  offers the newer version. An offer is bound to its owner, subject type, stable
  subject ID and the subject's revision (`subject_revision`: a route's `revision`,
  else the row's `updated_at`); a system subject is owned by the system user, and two
  owners' same-named roles get separate offers.
  Accepting revalidates every target against current non-retired offerings and writes
  with an update on that revision; a stale accept returns `offer_stale` (409), writes
  nothing and supersedes the offer. Each reconciliation supersedes open offers that no
  longer apply, and reopens one when it applies again, bound to the current revision.
- A model is retired when a provider with a live list has not listed it in three runs
  over at least 72 hours under its current configuration, or when the catalog lists it
  under `retired`. Misses count only for a model last listed under the configuration
  of the run; a run under another configuration resets them, and evidence recorded
  under an older configuration never makes a model retired. A pinned route
  or role moves only as a whole: to one successor version (newest of the family, else
  the catalog successor) that every one of its providers offers, and only when the
  whole replacement validates. The notice is staged in the same transaction as the
  move. Otherwise the subject stays unchanged and a `model.retired_unresolved` notice
  asks for a choice until a later move supersedes it.

## Notices

Model notices are system notices (`core/inbox.SystemNotice`, docs/specs/07 and the
Setup spec): typed, deduplicated per person and key, resolved by their owner, and with
Fix it, which sends the notice to the person's main assistant, for every problem kind.
The planner (`ModelPlanner._problem_notices`) owns them; each pass that commits keeps
one open notice per open problem and resolves the ones whose problem is gone.

| Kind | Dedupe key | Subject | Meaning |
|---|---|---|---|
| `model.update_available` (info) | `model-offer:<offer_id>` | `code` = offer ID | an open offer; accept or dismiss it |
| `model.retired_unresolved` (warning) | `model-offer:<offer_id>` | `code` = offer ID | a retired model without a successor on all of the subject's providers |
| `capability.missing` (warning) | `model-capability:companions` | `capability` = first missing companion role | active agents use Mnemory or Intaris evaluation and no provider serves a companion role |

Recipients: a global subject's offer and the companion notice go to every active
administrator with audience `admins` (hidden once the person is no longer one); a
person's own subject goes to that person. `href` opens Settings → Routing with
`offer=<id>`. Accepting, dismissing or a refused accept (`offer_stale`) resolves the
offer's notices in the same transaction; a reopened offer reopens its notice as a new
occurrence. Fix it gives the assistant the offer ID, which `manage_routes`
`offer_accept` and `offer_dismiss` take.

Reports of what a pass changed are informational notices without Fix it, one per
event and owner: `model.updated_automatically` ("Models configured" on the first
setup, else "Models updated"), `model.retired_migrated`, `capability.added`.

A tool whose capability has no model returns the typed error
`capability_not_configured` with the role.

## Interfaces

HTTP (`cognis/api/routes/model_plans.py`):

| Method and path | Purpose |
|---|---|
| `GET /api/v1/model-plans` | the instance's plans (`plans`, `recommended`, `current`, `provider_presets`), `system_grades` (the grades the instance has, empty when it has none), and what the caller's own providers would fill (`personal_plans`, `personal_recommended`, `personal_provider_presets`, `personal_current`) |
| `POST /api/v1/model-plans/apply` | `{plan_id, scope, dry_run}`; `scope` `global` (default, administrators) or `user` (the caller's own grades); other fields are refused (422) |
| `GET /api/v1/model-grades` | the grades the caller's agents resolve, their own first (`owner_scope: user`), then the instance's |
| `POST /api/v1/model-grades/{grade}/mode` | `{mode, version_policy, scope}` |
| `POST /api/v1/model-routing/{role}/mode` | `{mode}` for an automatic role |
| `GET /api/v1/model-capabilities` | which features have a model |
| `POST /api/v1/model-discovery/refresh` | optional `provider_id` |
| `GET /api/v1/model-offers` | `status` filter; empty for all |
| `POST /api/v1/model-offers/{id}/accept` | optional `preview` |
| `POST /api/v1/model-offers/{id}/dismiss` | |

Tools: `manage_routes` operations `grades_get`, `plans_list`, `plan_apply` (with
`scope`), `mode_set` (with `scope` for a grade), `reconcile`, `offers_list`,
`offer_accept`, `offer_dismiss`; `manage_providers` operations `discovery_refresh` and
`capabilities_get`. Both call the same functions as the routes
(`model_plan_management.py`, `model_offers.py`).

UI: `ModelPlanPicker.svelte` with `scope` `global` (onboarding after a provider is
connected, Settings → Routing → Change instance plan) or `user` (Settings → Routing →
Choose my models: "Use this instance's models", which writes nothing, or "Add my own
subscription"), and `ModelGrades.svelte` (grades with Yours/Auto/Pinned, Use
automatic, model updates).

## Upgrade

The first reconciliation on an existing installation keeps explicit role rows as
pinned, fills unset roles automatically, creates the grades, and sends one notice to
administrators that lists what it configured.

## Known limits

- A provider edit can commit between the dispatch check
  (`LLMService._require_still_offered`) and the backend's own load of the provider
  configuration for the request. The request then goes to the new endpoint with a
  model only the old one listed. Every provider edit has the same window for saved
  models; the provider rejects an unknown model, and retry and fallback handle the
  error. Closing it would mean passing the checked provider row through the backend
  call.
