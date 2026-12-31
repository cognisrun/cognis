# Packages and Apps (v1)

Status: in implementation. This is the contract shared by the backend, the UI and
the first bundled package (Journal). Current code wins where it already exists.

## Terms

- **Package**: a versioned, declarative bundle: a skill, its `.cognis.py` tools,
  workflow definitions, Rich document templates, data schemas and a desired set
  of resources. Identified by `publisher.name` (bundled: `cognis.<name>`).
- **Install**: makes a package available. v1 has only bundled packages, which are
  installed instance-wide by bootstrap. No upload, store or federation in v1.
- **Configuration**: one working setup of an installed package owned by one user.
  It holds validated config values and a ledger of the resources it owns. A
  package may have many configurations per user (for example two journals).
- **App**: a configuration whose package declares `app`; shown as a launcher
  tile and an App page.
- **Plan**: the exact, typed list of operations that a configure, adopt or remove
  request would perform, computed by the core reconciler and persisted. A plan
  is applied unchanged or not at all.

## Principles

1. **Core applies.** Package content is declarative. The core reconciler computes
   the plan and the core applies it through Cognis service functions. Package
   code never runs during plan or apply in v1. What the user reviews is what runs.
2. **Managed like the rest of Cognis.** The configuration owner, or an agent acting
   for them within its normal permissions, plans and applies (REST, or the
   `package_plan` and `package_apply` tools), like schedules, workflows and
   settings. Provenance follows the caller exactly as `manage_schedules` records
   it: an apply by the person stamps schedules it creates or changes with
   `creation_origin = owner_configured` and clears `configured_by_agent_id`; an
   agent's apply stamps the provenance the agent loop decided for its turn
   (`owner_delegated` only when the agent acts for the owner, otherwise
   `agent_composed`) and the agent as `configured_by_agent_id`, in the same
   transaction, and its workflow edits re-derive the schedules that use them as
   an agent's `update_workflow` does.
3. **Desired state with a ledger.** Each resource has a stable key in the manifest.
   The ledger maps `(configuration, key)` to the live resource ID and the digest of
   the payload that was applied. The reconciler compares desired payloads with
   live resources (not only the ledger) and emits `create`, `update` (with a field
   diff), `delete`, `adopt` or nothing.
4. **Adoption.** An existing deployment (resources created before packages, for
   example by `journal_setup`) is taken over by an `adopt` plan: live resources are
   matched by the manifest's match rules, config values are derived from them, and
   the plan shows any update needed to reach the desired state. Applying an adopt
   plan of an up-to-date deployment changes nothing but the ledger.
5. **Stale protection.** Every operation carries a precondition: what it expects
   the live resource to be when it is applied (see Preconditions). Apply checks
   all preconditions before the first mutation (409 `plan_stale`, nothing
   written) and enforces each one again at its own mutation, with a CAS where the
   owning service supports it.
6. **Immutable list, sequential apply.** The reviewed operation list never
   changes, but apply is not atomic: SQL publications, schedules, workflows and
   documents commit in their own services. Apply runs operations in order and
   stops at the first failure; see Apply lifecycle for claims, receipts and
   recovery. Re-planning always starts from the actual live state.

## Package layout and manifest

A bundled package is a directory with `cognis-package.json` at its root. Paths in
the manifest are relative to that directory. Journal's package root is
`cognis/system_skills/journal/` (assets stay where they are).

```jsonc
{
  "schema_version": 1,
  "id": "cognis.journal",
  "name": "Journal",
  "version": "1.0.0",
  "publisher": "cognis",
  "license": "Apache-2.0",
  "summary": "Open loops (commitments, waiting-for, reminders, decisions) handled by your agents.",
  "description_asset": "README.md",            // optional, Markdown
  "requires_cognis": null,                      // reserved
  "skills": ["cognis-journal"],                 // skill IDs this package provides (v1: seeded system skills)
  "app": {                                      // optional; absent = skill-only package
    "icon": {"name": "<icon-set name>"},       // or {"image": "<declared image name>"}
    "accent": "amber",
    "category": "work",
    "entry": "dashboard"                        // resource key of the document the tile opens
  },
  "config_schema": { /* JSON Schema, see below */ },
  "agent_brief_asset": "setup.md",              // the setup guide, see Setup guide; seeds "Continue with agent"
  "adopt": {                                    // optional
    "inputs": {"journal": {"title": "Existing journal", "x-cognis": "artifact"}},
    "config": { /* config key -> expression over matched live resources */ }
  },
  "images": [{"name": "hero", "path": "images/hero.webp", "alt": "…"}], // optional, see Images
  "hooks": [{"name": "capture", "definition": { /* a prompt hook */ }}], // optional, see Hooks
  "resources": [ /* ordered, see Resource kinds */ ],
  "badge": { /* optional "needs you" count, see Apps */ }
}
```

### Setup guide

A package is a generic framework and its setup guide teaches the person's agent to
build their setup on it: [Apps Are Frameworks](../../AGENTS.md#apps-are-frameworks).
`agent_brief_asset` names the guide, `package_get` without a `configuration_id`
returns it as `agent_brief`, and "Continue with agent" starts from it where offered. The manifest accepts a package without one, but
an app should ship one. It covers, as briefly as the app allows:

1. **Ask**: what the person needs and what they already use, before any setting; then
   each setting that needs their answer, what cannot be changed later, and defaults.
2. **Connect**: how to connect their sources, also one the app has no ready-made
   support for, and what the agents need access to.
3. **Check**: how to run it once with their data, what the result must show, and what
   health does and does not prove.
4. **Maintain**: how to change it, and what to look at when it gets noisy or misses
   something.

An app without sources or schedules skips what does not apply. The guide links to
the `cognis-packages` skill for the mechanics and to the app's own skill for its rules
instead of repeating them. Examples are synthetic and name no particular setup. The
authoring skeleton (`cognis/system_skills/packages/templates/package-skeleton/`) starts
with such a `setup.md`.

### Hooks

`hooks` (at most 16) lists hooks the app brings. Each has a `name` (`^[a-z][a-z0-9-]{0,47}$`,
unique) and a `definition` in the hook definition format of `docs/guide/agent-hooks.md`.
An app hook must be a prompt (`action: prompt`); its templates are validated with the
manifest. It exists as `app:<package id>:<name>` for the owner of a setup of the app
that is not removed, read from that owner's newest set-up release
(`PackageVersionRow.manifest`, so resolving it reads no package files), read-only like
a bundled hook. Setup creates no assignment: the setup guide asks the agent to enable
the hook for the person's agents (`manage_agents` `hook_assignments_put`), or the person
turns it on in the agent's settings. Removing the setup stops its hooks; their
assignments stay until removed. The Journal brings `capture` ("Capture open loops").

### Expressions

Manifest values are JSON literals unless they are one of these objects:

- `{"$eval": "<expression>"}` evaluates a constrained Jinja expression with the
  existing workflow sandbox (`cognis/core/workflow_rendering.py`) and returns a
  native JSON value.
- `{"$text": "<template>"}` renders a constrained Jinja template to a string.
- `{"$asset": "<path>", "as": "text" | "json"}` loads an asset verbatim.

Asset content is never rendered with Jinja (workflow assets contain runtime
`{{ vars.* }}` templates). The evaluation context is:

| Name | Value |
|---|---|
| `config` | validated config values with schema defaults applied |
| `owner_email` | configuration owner |
| `configuration_id` | `pcfg_…` |
| `res.<key>.id` | live ID of an earlier resource; a planned-but-new resource yields a placeholder `"<new:key>"` in the plan, replaced at apply |
| `matched` | (adopt only) live resources found by match rules, by key |
| `item` | current element in a `for_each` resource |

Extra filters available to manifests: `sha256_12` (first 12 hex chars of the
SHA-256 of a string) and `digest12` (same over canonical sorted-key JSON).

### Config schema

JSON Schema (draft 2020-12 subset: `object`, `array`, `string`, `integer`,
`number`, `boolean`, `enum`, `default`, `minItems`, `maxLength`, `pattern`,
`required`, `title`, `description`). Cognis extensions:

- `x-cognis`: widget for a string: `agent`, `agent_profile`, `executor`, `artifact`, `timezone`,
  `project`, `credential`, `cron`.
- `x-cognis-profile-of`: required on an `agent_profile` field, the `agent` field next
  to it whose profiles it offers. Empty means the agent's own setting. The planner
  refuses a profile the agent does not have or has turned off (422 on the field). The
  value goes to a schedule's `agent_profile_id` or, through workflow `overrides`, to a
  step's (`/steps/<n>/agent_profile_id`, where an empty value is no override).
- `x-cognis-filter`: widget filter, e.g. `{"mime_type": "application/x-duckdb"}`.
- `x-cognis-agent: true`: the field needs judgment; the form offers
  "Continue with agent".
- `x-cognis-create-only: true`: changing it after creation is rejected by the
  planner (for example a new journal's timezone).

The server validates config against the schema before planning (422 with paths).

### Resource kinds (v1)

Every resource has `key`, `kind`, optional `when` (`$eval` boolean) and optional
`for_each` (`$eval` list; the key becomes `<key>[<item_key>]` where `item_key` is
a `$eval` given in `for_each_key`). Kinds:

| Kind | Desired fields | Identity / match | Apply via |
|---|---|---|---|
| `duckdb_artifact` | `create_sql` (asset paths and literal SQL), `create_params`; `maintain` list of `{name, sql, digest_row}`: idempotent statements (`CREATE OR REPLACE`) run when the digest of their SQL differs from the value stored in `digest_row` (a `meta` key), and with every step after the first such step, in order (a later step's views may read what an earlier step replaces); `version` `{key, value, message, upgrade_from?}`: the stored version must equal `value`, except that a version listed in `upgrade_from` (explicit, never a range) plans an update that reruns every maintain step in order, and one step must set `key` to `value` in that same data commit (the applier refuses the commit otherwise), so a failed migration leaves the old version and data and can be planned again; any other version is refused with `message`; `health` `{sql}`: a read-only query on the file, which must not depend on the current time, for the health issue `data_stale`; `rehearse` list of `{name, title, sql, params?, agent?}`: the app's own work (a merge, say), which every plan of an existing ledger runs after the planned maintain steps on a throwaway copy of the data, as `agent` (an expression, else the owner), publishing nothing; an SQL failure becomes a plan warning before apply | adopt input or ledger | agentless human publication with `controller_sql` (`cognis/core/data_sql.py`): owner = configuration owner, `owner_agent_id` NULL, MIME `application/x-duckdb`, filename fixed by the publisher (`dataset.duckdb`) |
| `duckdb_rows` | `artifact`, `table`, `key_column`, `value_column`, `rows` map; optional `event` row appended on change | ledger key | one `data_sql` commit with `expected` head; its precondition is the managed rows' current values, not the whole head |
| `artifact_grant` | `artifact`, `agent_id`, `permission` | (artifact, agent) | `cognis/core/artifact_sharing.py`; the ledger records `created`, `upgraded` (with the prior permission) or `observed` (access already present: owner agent, inherited or explicit) |
| `workflow` | `workflow_id`, `definition` (`$asset` json), `overrides` (JSON pointer → value), `derived` (JSON pointer → a named derivation evaluated at plan time and again at mutation time from current state, e.g. Journal's `check_tools`), `shared: true` when several configurations of one owner use it | `workflow_id` | `create_user_workflow` / `update_user_workflow` with a definition-digest CAS (new `expected_digest` parameter, also accepted by the `update_workflow` tool) |
| `schedule` | `name`, `workflow_id`, `agent_id`, `agent_profile_id` (optional; a package that leaves it out keeps the live schedule's profile while its agent stays), `cron_expr`, `timezone`, `vars` (stored as `task_template.vars`), `task_title`, `task_description`, `trigger_lineages`, `precheck`, `allow_silent_completion`, `enabled` | `match` over the owner's live schedules (Journal: `workflow_id`, `agent_id`, `task_template.vars.journal`) | schedule service functions; extract update/delete from `api/routes/schedules.py` into `core/schedule_management.py`. Unrelated `task_template` fields are preserved on update |
| `rich_document` | `template` asset, `bindings` (`${name}` placeholders), `patches` (JSON Patch after filling), `execution_agent` | adopt by `match` expression (Journal: `meta.dashboard`) or ledger | a canonical Rich publication for a human author with an explicit, validated execution agent (see below) |

Rich templates use the placeholder syntax Journal already uses:
`${t:key}` text, `${q:key}` text escaped for a SQL string literal, `${name}`
binding. Text comes from the package's language catalogs (below). A
`rich_document` is created once. Later plans check the template, catalogs,
language and bindings against the ledger and compare patched custom view
sources with the live document. An update requires the live head to be
the revision the ledger recorded; otherwise the operation is `kept`
("changed locally") and nothing is written. An adopted document is never
treated as package-authored: its ledger entry records the live head as observed,
and template updates apply only after a later package version changes the
template.

**Languages.** A package brings `locales/<tag>.json` catalogs (flat
`key → text`) and names the complete one `default_language`; other catalogs may
leave keys out and fall back to the default per key. `${t:key}`/`${q:key}` work
in Rich templates, assets read through `$asset`, and string literals of
resource expressions (SQL in `duckdb_rows`, schedule and workflow fields).
Agent-facing skill text is not translated. With more than one catalog the
platform adds a `language` field to the setup form (a package may not declare
one); its default for a new setup is the person's Cognis display language
(`ui.preferences` `display.language`) when the package has it, else
`default_language` (also when the person follows the browser, which the
server cannot see). The ledger records the language a document was rendered in;
changing it plans a normal update. Catalog keys with a dot are store listing
keys: `store.name`, `store.tagline`, `store.summary` (for the web store's
index), `store.screenshot.<n>` (caption), plus `README.<tag>.md` beside the
description. The in-app catalog and product page read them from a bundled or
instance package's own files and from the store index's per-version `i18n`
(which lists every language a version comes in, the default first); instance
package cards are built from release rows without their files and stay in the
default language. The validator rejects keys the
default catalog lacks (in other catalogs, templates or the manifest), a
`README.<tag>.md` without a catalog and catalogs mixed with `labels`, and warns
for keys a catalog falls back on.

Releases made for Cognis 0.24 may still carry a per-resource `labels` file
(`{tag: {key: text}}`) with `language`. It is read as that package's catalogs
(its `language` is the default; one catalog offers no language field) and
renders exactly as on 0.24; the validator warns. This read is removed once the
store republishes its apps with `locales/` and no setup is pinned to a labels
release.

**Images.** A package declares at most 32 `images`: `name` (`^[a-z][a-z0-9_]{0,47}$`,
unique), `path` (a file directly under `images/`) and optional `alt`. The validator
and the release loader read every file and decode it fully (every frame of an
animated one): PNG, JPEG or WebP of at most 1.5 MiB, recognized by content, not by
name. SVG is accepted only for the image `app.icon.image` names, at most 64 KiB
before and after sanitizing (scripts, event handlers and external references
removed); the sanitized bytes are what is saved. The icon's `alt`, or the app name
without one, is its accessible name and must be at most 64 characters. A raster
image must also fit the Rich media limits (at most 16384 px a side and 64
million pixels), checked before it is decoded, so a release that validates never fails while it is applied.

A Rich template names an image as the whole string `pkg:<name>`, and only in a
media reference: `media.ref` of a `figure`, `hero`, `card` (also inside a
`card_grid`) or `custom` block, a value of a custom block's `assets`, a query
gallery's `fallback_image.ref` and `metadata.viewer_identity.icon.ref`. The
reference is resolved in the template as written, before labels and bindings, so
a value a person enters at setup is never read as one. A name the package does not
declare, or `pkg:<name>` as any other whole value (text, alt, action input), is an
invalid template; text that merely contains `pkg:` is left alone. Rich patches
never resolve images, so a `pkg:<name>` value the package writes in a patch is
refused as well; values a person enters at setup are never read as references. The SVG icon may
appear only as the header icon, never in document content. Validation and every
plan run the same check.

Setup saves each image once as a file of the owner (purpose
`<namespace>__package_images`, ledger kind `package_image`, resource key
`image.<name>`) before any document, and replaces `pkg:<name>` with that file's
exact `art_` revision, so published documents hold plain IDs and viewers and
exports need nothing new. Every setup of a package shares that purpose, so it is
never a viewing grant: a document's `image_purpose` or `document_purpose` that
names it (or any purpose ending in `__package_images`) grants nothing, and a
viewer loads a package image only through the exact revision the document's media
manifest names. The plan shows `create`, `update` (the digest changed,
or the exact revision the setup saved is gone: a new revision of the same file; a
format change starts a new file) or `noop`. The entry document's digest includes
which image the header shows, so choosing another icon updates it.
The ledger's `detail.revisions` keeps every revision a setup saved, so a document
revision that still shows an earlier picture stays in scope. Images are never
deleted by the app: an update leaves the earlier revisions in place, and remove
plans mark them `kept`, so uninstalling leaves them in the person's Library like
the app's documents, and every document revision keeps showing the picture it
was published with. Files a
document shows are in use (media and custom assets are indexed as uses), so the
Library refuses to trash them while a document revision shows them.

`app.icon.image` sets the entry document's header icon
(`metadata.viewer_identity.icon`) only when its template sets none. An app's
document is wholly its template: a new revision never carries over an identity
or icon an earlier release set, and reuses no media key whose file the setup no
longer records. App tiles
and the App page keep the store listing icon.

**Rich publication from apply.** Today `write_artifact_document` routes Rich MIME
to the deliverable writer, which requires a conversation, and Rich actions need an
owner agent. Add one canonical function in the deliverable layer that publishes a
Rich document authored by a human user with an explicitly named execution agent
(`owner_agent_id`), validating that the user owns the agent and that the agent can
read every declared data source. Do not impersonate a conversation. Apply grants
the execution agent access to the journal before publishing. Media and custom
block assets of such a document may be only the exact image revisions the
setup's ledger records (`own_files`), live files of the person; nothing else the
person or the agent could read. Serving such a custom asset (author agent null,
no conversation or task) checks the owner's live file and the document's
declared assets.

**Delete and remove.** A `remove` plan (and a resource no longer desired) does:
schedules first (disabled, then deleted; tasks already running finish; claimed
fires are not cancelled), then workflows (only when no live schedule of the owner
and no other configuration references them, which covers `shared` workflows and
unadopted journals), then grants (only `created` grants are revoked and
`upgraded` ones restored to their prior permission, each only when the current
permission is still the one the package set and no other configuration's ledger,
no retained schedule of that agent referencing the artifact, and no running task
of that agent on one of the configuration's workflows still relies on it;
otherwise the grant is kept and the operation says why). Data artifacts, documents and
`duckdb_rows` are never deleted in v1: a remove plan detaches them from the
configuration and says so. Trashing stays a Library action.

## Persistence

New tables (Alembic migration + idempotent bootstrap, SQLite and PostgreSQL):

- `package_versions`: `package_id`, `version`, `source` (`bundled`, `instance`,
  `store`, or `federated` for a package of another Cognis instance), `manifest`
  (JSON), `content_hash`, `created_at`. Bootstrap upserts bundled packages.
  Published and fetched releases: [apps-store.md](apps-store.md); `federated`:
  [08-federation.md](08-federation.md), section 13.2.
- `package_configurations`: `configuration_id` (`pcfg_…`), `package_id`,
  `package_version`, `owner_email`, `project_id` (nullable), `title`, `config`
  (JSON), `status` (`active`, `needs_attention`, `removed`), `status_detail`,
  `created_at`, `updated_at`.
  Also `claim_plan_id` (nullable) and `ledger_version` (integer).
- `package_ledger`: `configuration_id`, `resource_key`, `kind`, `resource_id`,
  `payload_digest`, `observed_revision`, `detail` (JSON, e.g. grant
  `created`/`upgraded` with prior permission), `applied_at`; unique
  `(configuration_id, resource_key)`.
- `package_claims`: unique `(owner_email, package_id, primary_identity)` row that
  prevents two configurations or concurrent new/adopt plans for the same primary
  resource (the journal lineage).
- `package_plans`: `plan_id` (`pplan_…`), `owner_email`, `package_id`,
  `package_version`, `configuration_id` (nullable for a new one), `action`
  (`configure`, `adopt`, `remove`), `config`, `operations` (JSON, including
  `expect`), `plan_hash`, `status` (`pending`, `applying`, `applied`, `failed`,
  `stale`, `interrupted`, `discarded`, `expired`), `operation_results` (JSON),
  `created_by_agent_id` (nullable), `creation_origin` (the provenance of the
  caller the plan was computed for), `applied_by_agent_id` (nullable),
  `created_at`, `claimed_at`, `expires_at` (24 h). Migration 214 creates the
  tables; 215 adds `creation_origin` and `applied_by_agent_id` (null on plans
  made before, which a person made).

Secrets never appear in config, plans or ledger (credentials are references).

## Operations in a plan

```jsonc
{
  "index": 3,
  "resource_key": "schedule.handler[riker]",
  "kind": "schedule",
  "action": "create" | "update" | "delete" | "adopt" | "kept" | "noop",
  "resource_id": "sched_…" | null,
  "title": "Schedule “Journal handler - riker”",
  "summary": "0 7-21 * * * Europe/Prague as riker, precheck, trigger on journal",
  "payload": { /* full desired payload, secrets as references */ },
  "diff": [{"path": "/cron_expr", "from": "…", "to": "…"}],   // update only
  "risk": null | "deletes" | "runs_code" | "grants_access"
}
```

`noop` operations are returned (the UI collapses them) so the review can show the
whole configuration. For a caller that may grant approvals (the person, or an
agent acting for the owner), a schedule whose `creation_origin` does not grant
prechecks gets an explicit `update` with the detail `repair_provenance`;
schedules that already grant are left untouched by adoption. A plan computed for
a caller that may not grant (`agent_composed`) has no `repair_provenance`; its
updates of a granting schedule show the `creation_origin` change, and a workflow
edit warns that the schedules using it lose their approval. Applying a plan
computed for the other kind of caller is 409 `plan_stale` with nothing written.
`plan_hash` is SHA-256 over canonical JSON of `{package_version, config,
operations}`.

**Values that depend on a resource created in the same plan** (a new journal's
lineage ID and IDs derived from it, such as `journal-collect-<id[4:16]>`) are
shown in the plan as typed placeholders inside payloads:
`{"$new": "journal", "slice": [4, 16], "prefix": "journal-collect-", "suffix": ""}`
(a string composed from the created resource's ID), rendered as
`journal-collect-<new journal>` in the UI. A placeholder may appear anywhere a
string may appear, including inside template bindings. Values computed from
substituted payloads (the workflow digest tag) are shown as `<computed at
apply>` and computed after substitution with the same function as for an
existing journal. Apply substitutes deterministically; nothing else may differ
from the reviewed payload. The hash covers the placeholders, not the substituted
values.

### Preconditions

Each operation stores `expect`, checked before the first mutation and again at
its own mutation:

| Kind | `expect` |
|---|---|
| `workflow` | `digest`: full digest of the live definition, used as the CAS value; the diff shown to the user compares a normalized definition with derived fields (below) masked; or `absent` |
| `schedule` | digest of its configuration fields only (`name`, `workflow_id`, `agent_id`, `agent_profile_id` when set, `cron_expr`, `timezone`, `task_template`, `trigger_lineages`, `precheck`, `allow_silent_completion`, `enabled`); provenance is not configuration (a workflow edit earlier in the same apply re-derives it, and apply stamps its caller's on every schedule it creates or changes), and fire bookkeeping (`next_fire_at`, `last_*`, `updated_at`) is ignored; or `absent`. A `repair_provenance` update also expects the full digest of its workflow's definition as reviewed, so provenance is never granted to a workflow edited after review. Because the digest leaves provenance out, an `update` also expects `grants`: whether the schedule's approval was granting at review. Preflight and the update's own row-locked check compare it, so an apply never replaces an approval that was restored or removed after review. The one planned change is a workflow `update` earlier in the same apply by a caller that may not grant: it takes the approval of that workflow's schedules away (the plan warns so), and their later updates expect that. That workflow update first checks, under the workflow's and the schedules' locks, that the schedules the plan still updates have their reviewed approval, so it never takes one granted after the review |
| `artifact_grant` | current permission of the agent on the artifact (or none) |
| `duckdb_rows` | current values of the managed keys |
| `duckdb_artifact` | `absent` for create; schema version and maintain digests for maintain |
| `rich_document` | live head revision, or `absent` |
| all | configuration ledger version at plan time; apply compares against it plus the increments made by this apply |

Every precondition is checked inside the mutation's own transaction where the
service has one (workflow and schedule updates under their row lock, SQL commits
with `expected` heads, artifact grants), otherwise immediately before the call.

### Apply lifecycle

1. Authenticate like other management (REST: `require_current_user` and
   `forbid_mutation_for_viewer`; tools: the chat's user, active and not a
   viewer), require `plan.owner_email == user.email` (otherwise 404), and refuse
   a plan computed for the other kind of caller or a `plan_hash` that is not the
   plan's (409 `plan_stale`). These refusals come before recovery of the owner's
   abandoned applies, so a refused call writes nothing. The claim records
   `applied_by_agent_id` for an agent's apply; a claim released before anything
   was applied clears it.
2. Claim: one transaction moves the plan `pending → applying` (CAS on status and
   `plan_hash`) and takes the configuration claim (`package_configurations.claim_plan_id`;
   for a new or adopt plan, a unique claim row on `(owner_email, package_id,
   primary resource identity)`, e.g. the journal lineage). A second apply gets 409.
3. Check all preconditions; on mismatch release the claim, mark the plan
   `stale`, 409 `plan_stale`.
   The claim carries a random `claim_token` stored on the plan. Every ledger and
   result write checks the token in its transaction, and every mutation checks it
   in its own transaction where the service has one, so a fenced (recovered)
   worker cannot continue. `package_claims` rows are durable: they belong to the
   configuration (the journal stays claimed by its configuration after apply)
   and differ from the temporary apply claim.
4. For each operation in order: record the attempt (`operation_results[i] =
   {status: "running", started_at}`) in its own transaction; perform the
   mutation with a recoverable identity derived from `"{plan_id}:{index}"`:
   the SQL publication `call_id` (its receipt returns the created lineage), the
   deliverable ID passed to the Rich writer (`deliverable_writes` accepts a
   caller-supplied ID), a deterministic schedule name/`task_template` marker and
   the fixed workflow ID; then write the ledger row and the result in one
   transaction.
5. On failure: record the error on the operation (`error_code` and a message the
   package wrote; upstream SQL, guard, storage and library text is logged by code
   only and never stored or returned), mark the plan `failed` and the
   configuration `needs_attention`, release the claim. Planning maps live-read
   failures the same way: data without what the package reads is 422
   (`adopt_invalid` when adopting, else `resource_invalid`), any other read
   failure 409 `resource_unavailable`.
6. On success: plan `applied`, configuration `active`, release the claim.
7. Recovery: a plan left `applying` beyond a lease (10 minutes, or at controller
   startup for plans of a dead replica) is marked `interrupted` and the
   configuration `needs_attention`. Recovery first takes over the lost worker's
   claim, then records in the ledger only what the unfinished operation provably
   committed: workflows and shares from a receipt written in the mutation's own
   transaction (naming the exact row or share), schedules, documents and the
   journal from the identity only that operation produces. A workflow or share
   the owner created or replaced meanwhile is never recorded as the package's.
   Planning then reads the ledger. An interrupted plan is never resumed or
   replayed.

Known v1 limit: after a valid ledger write, an owner who deletes and recreates a
managed workflow under the same ID, or revokes and re-grants the same share, is
not detected; a later remove plan lists it as the package's (the owner still
reviews that plan). Planned fix: store the incarnation (row creation time, share
write time) in the ledger and report a mismatch as `kept`.

## API

Routes authenticate like other management routes (session or API key; viewers
cannot plan, apply or discard); all objects are owner-scoped (no admin bypass).

| Method and path | Purpose |
|---|---|
| `GET /api/v1/packages` | Catalog: `PackageSummary[]` (id, name, summary, version, app icon/accent/category, skills, configuration count of the caller) |
| `GET /api/v1/packages/{package_id}` | `PackageDetail`: summary + description Markdown, config schema, adopt inputs, resource overview, permissions summary, the caller's configurations |
| `GET /api/v1/package-configurations` | Caller's configurations: `PackageConfigurationSummary[]` (id, package id/name, title, status, app icon/accent, entry document ref, badge count or null, updated_at, `health_status`, `health_issue_count`) |
| `GET /api/v1/package-configurations/{id}` | `PackageConfigurationDetail`: summary + config + ledger resources (key, kind, resource_id, title: the live name where the resource has one, the agent of a grant, else the package's title or the key) + `health` |
| `POST /api/v1/package-plans` | Body `{package_id, configuration_id?, action, config?, adopt?: {input: id}}` → `PackagePlan`. For `adopt`, omitted config is derived and returned in `config`. 422 on invalid config, 409 `adopt_conflict` when the primary resource is already claimed |
| `GET /api/v1/package-plans/{plan_id}` | `PackagePlan` |
| `POST /api/v1/package-plans/{plan_id}/apply` | Body `{plan_hash}` → `PackagePlanResult` (status, configuration_id, applied_by_agent_id, applied operation results). 409 `plan_stale` / `plan_not_pending`, 404 when the plan is not the caller's, 403 for a viewer |
| `POST /api/v1/package-plans/{plan_id}/discard` | Mark discarded |

`PackagePlan` = `{plan_id, package_id, package_version, configuration_id, action,
config, operations[], plan_hash, status, created_by_agent_id, applied_by_agent_id,
created_at, expires_at, warnings[], operation_results[]}`. `operation_results` is empty until
the plan is applied; apply returns the same list, so a reloaded Review (for example
the chat card of an applied plan) shows what each operation did.

### Health

`needs_owner_approval` (error) is reported for each live managed schedule
outside `GRANTING_ORIGINS`, matching the planner's repair regardless of step
type. The summary flag of the same name lets owners start review from the list.

Health is computed on every read (`cognis/core/packages/health.py`); there is no
table and no job. `PackageHealth = {status: ok | warning | error, issues[]}`,
with `status` the worst severity. An issue is `{severity, code, title, message,
resource_key, schedule_id, task_id}`; `title` is the resource's live title (as in
`resources`) or the configuration's, and `message` is fixed text, never an
upstream error.

| Code | Severity | When |
|---|---|---|
| `apply_failed` | error | The configuration is `needs_attention`; the message ends with its stored `status_detail`. |
| `resource_missing` | error | A ledger resource is gone: a workflow or schedule deleted, a data file or document lineage deleted or in Trash, or a grant's agent has less access than the manifest's `permission` for it. Access is decided as the planner's `access_of` does: the file's own agent owns it; any other agent must be an active agent of the owner and has the higher of its explicit share and its inherited access (write in the file's project, read through another source). So health reports a grant missing exactly when a new plan would recreate or upgrade it. A missing data file of the configuration also stands for its rows and grants. |
| `schedule_disabled` | warning | A managed schedule is off while the plan applied last for the configuration wants it on. "Last" is apply order (the newest `claimed_at`; applies of one configuration hold its claim one at a time), not the order plans were computed in. |
| `task_failed` | error | The newest task (`source_type` `scheduler`) of a managed schedule failed, and no later completed task did the same work: the same workflow with the same `vars`, whatever started it. A workflow's `work` (`{"<var>": "<step>.<output>"}`) makes that step's completed output the run's value of the var, for a run that does other work than its vars say (a quick sweep that ran a requested full one). Also, without a task, when the schedule's precheck failed at least twice in a row, including when that turned the schedule off: such runs fail before a task exists. |
| `task_waiting` | warning | That newest task is paused (a question, approval or gate). |
| `data_stale` | warning | The app's own data says it has not read something for too long: a data file's `health.sql` returns `label`, `since` and `stale_at` per source. The rows are kept per revision of the file and compared with the current time on read. The app page, the list and the tools show it; it makes no notice on the dashboard. |
| `profile_missing` | warning | A profile the configuration names is no longer one the agent can run with. The app goes on: work of an installed app falls back to the agent's own setting. |

Issues are ordered errors first, then by resource key. The list computes all
its configurations' health with a fixed number of queries (one ledger query,
then one per resource kind, the last applied plans and the newest tasks).

Pydantic models live in `cognis/api/models.py` (or a focused module next to it)
and are mirrored in `ui/src/lib/types/api.ts`; contract coverage in
`tests/unit/test_api_contracts.py`.

## Controller tools

- `package_list` (read-only): catalog + the caller's configurations, each with its
  `health_status` and `health_issue_count`, plus what Cognis Store
  (`store_packages`) and trusted instances (`instance_packages`) offer.
- `package_get` (read-only): package detail incl. config schema and agent brief,
  or, with `configuration_id`, the configuration detail with its full `health` and
  its `update` (`installed_version`, `available`, `offered_version`, `waiting_for_ok`),
  decided by the Store catalog's own `update_available` rule.
- `package_plan`: computes and persists a pending plan for the conversation's user
  (`created_by_agent_id` = agent), for the turn's provenance. Returns the plan
  summary, `plan_id` and `plan_hash`. It changes nothing else. The chat renders
  the result as a review card; Apply on the card calls the REST apply route as
  the person.
- `package_apply(plan_id, plan_hash)`: applies one of the user's pending plans
  through the same service path as REST (claim, preconditions, identities,
  ledger, failure handling, error text) and returns the REST result plus a
  one-line summary. Its `operation_results` list the operations that changed
  something (each with its plan `action` and `title`); operations the plan marked
  `noop` are left out and counted in `unchanged`, the figure `package_plan` reports. The hash names the exact plan the agent saw; any agent of
  the owner (or the owner) may apply a plan another agent computed.
- `package_discard(plan_id)`: discards a pending plan.
- `package_status(configuration_id, text, tone?)`: sets the one status line (1 to 80
  characters, plain text, tone `neutral` or `attention`) the dashboard shows for the
  owner's setup: the dock tooltip, the apps strip and, for My Day, the home greeting. It
  is state, not a change of the app (the setup's `updated_at` stays), and a line older than
  18 hours is no longer returned as `status_line` on the setup summary. A package's own
  program steps call it through the same tool (My Day does at the end of every publish).
  Like the others it is search-only.

All five are search-only on every surface: they are in the seeded `deferred`
list of `system:default`, which the other system step profiles inherit, so an
agent finds them through `search_tools` and no chat carries their schemas. The
`cognis-packages` system skill links them (`linked_tool_ids`), so loading it
makes them available, and holds the procedure: find, plan, apply only when the
user asked for the change, discard, re-plan after `plan_stale`, and check health
(with the task tools for a `task_id`). A package's own skill (the Journal's)
holds only its domain rules and points at it.

The mutating tools are side-effecting and never read-only, so Intaris admits each
call as it admits `manage_schedules`; a denial applies nothing. `package_apply` is
also non-bypassable: an agent's allow rule does not skip its evaluation.
`package_plan` (which writes only a pending plan) and `package_discard` follow
the agent's rules like other management tools. An agent whose guardrails are
disabled runs every tool without evaluation, as everywhere else in Cognis. The
tools act for the chat's user, who must be active and not a viewer; a shared
agent in another person's chat acts for that person and sees only their plans.

## UI

- Overview: an **Apps** tab in the dashboard strip with one tile per active
  configuration that has an app (icon, accent, title, badge, status).
- `/apps/{configuration_id}`: App page (entry document, resources, status,
  Settings → Configure → Review, Remove → Review).
- `/packages`: catalog and package detail with **Set up** (new configuration) and
  **Adopt existing** (adopt inputs) actions.
- Configure form rendered from `config_schema` with the `x-cognis` widgets and a
  **Continue with agent** button that opens a conversation with the chosen agent,
  seeded with the agent brief, the package ID and the current form values.
- Review: summary, permissions/risks, operations grouped by kind with expandable
  payload and diff, collapsed `noop`s, Apply and Discard. Reused inline in chat for
  `package_plan` tool results.
- Library: an **Apps** tab listing configurations and their documents.

## Journal package (cognis.journal 1.0.0)

Config (defaults for a new journal in brackets; defaults never apply to a matched
resource): `collector` {`agent_id`, `cron` [`*/30 7-21 * * *`], `enabled`
[true]}, `handlers[]` {`agent_id`, `agent_profile_id` [empty], `active_days` [1..7], `cron`
[`0 7-21 * * *`], `enabled` [true], `extra_vars` [{} — other `task_template.vars`
kept as found]}, `timezone` [required; the form pre-fills the browser's zone, create-only], `language` [platform
field from `locales/en.json`, `locales/cs.json`], `quiet_hours` [`22-7`, create-only],
`triage_rules` [empty; `x-cognis-agent`], `review` [null] or {`agent_id`,
`agent_profile_id` [empty], `cron`
[`0 18 * * 0`], `enabled`}, `export` [null] or {`target` (artifact), `cron`
[`0 6 * * *`], `enabled`}, `dashboard` [true].

**Adoption** of a journal created by `journal_setup` (adopt input `journal`):

1. Validate the artifact is a journal on schema 2 owned by the caller; otherwise
   422 with the reason (`journal_migrate` first).
2. Discover before deriving config: the owner's schedules whose `workflow_id` is
   one of `journal-handler-<sha12(owner)>`, `journal-collect-<id>`,
   `journal-export-<id>`, `journal-review-<id>` and whose
   `task_template.vars.journal` is the lineage; workflows by those IDs; grants on
   the lineage; `meta` rows; the deliverable lineage in `meta.dashboard`.
3. Derive config from what was found, preserving every schedule's own cron,
   active days, enabled state and extra vars. Collect/review/export schedules
   map to `collector`/`review`/`export`; each handler schedule to one `handlers`
   item. Two candidates for the same slot (for example two collect schedules or
   two review schedules for different agents) are a conflict: the first by
   `created_at` is not chosen silently: the adopt request fails with 422
   `adopt_ambiguous` listing the candidates, and the request must name the
   schedule to manage per slot (`adopt.select: {slot: schedule_id}`); the others
   are then reported as `kept` (unmanaged, untouched). Nothing is replaced while
   an old schedule still runs. The export schedule keeps its own agent
   (`export.agent_id`).
4. Plan: an up-to-date deployment yields only `adopt`/`noop` operations, plus
   `update … repair_provenance` for schedules whose origin does not grant
   prechecks. Workflow equality compares the normalized live definition with
   derived fields masked, not only the digest tag. An adopted dashboard keeps its
   lineage and its execution agent.

Resources, in order: `journal` (duckdb_artifact: `schema/v2.sql`; maintain
`guard.sql` with `meta.guard_digest` = digest12 of its text, and `export.sql` +
`notice.sql` with `meta.views_digest` = digest12 of the ordered JSON list
`[export.sql text, notice.sql text]`, exactly as `journal_setup` computes them; create seeds meta `schema_version`, `timezone`,
`quiet_hours`, `check_failure_limit`, `allowed_tools`), `grants` (write for
handlers ∪ collector ∪ review agent), `workflow.handler` (shared,
`journal-handler-{sha256_12(owner_email)}`), `workflow.collect`
(`journal-collect-{journal[4:16]}`, program code from `programs/collect.py`,
`derived: /steps/0/program/tools = check_tools`), optional
`workflow.export` / `workflow.review`, `dashboard` (rich_document from
`dashboard/dashboard.rich.json` + `locales/`, patch
`/params/agent/options`), `settings` (duckdb_rows in `meta`: `owner`,
`collector`, `collect_workflow`, `dashboard`, `triage_rules`), schedules
`collect`, `handler[agent]`, optional `export`, `review` (match `workflow_id`,
`agent_id`, `vars.journal`; `precheck: true`, `allow_silent_completion: true`,
handler `trigger_lineages: [journal]`; task title and description rendered as
`journal_setup` does). Workflow definitions keep the existing tag scheme:
`cognis-journal:` + first 12 hex chars of `sha256(json.dumps(definition,
sort_keys=True))` (default separators) computed over the definition including
`workflow_id` and before the tag is appended, so an up-to-date deployment adopts
with no workflow change. A new dashboard's `execution_agent` is the collector,
which has a write grant on the journal before the dashboard is published (its
actions write the journal).

`allowed_tools` and check-tool canonicalization stay owned by `journal_add_check`.
The derivation `check_tools` is `["builtin:data_sql", *sorted distinct tool of
enabled checks]`, read from the journal (only canonical IDs containing `:`; a
non-canonical tool makes the plan warn and keep the live list). Both writers of
the collect workflow compute it from current checks at mutation time and write
with the definition-digest CAS: package apply, and `journal_add_check`, which
changes to read the live definition, replace only `/steps/0/program/tools` and
retry once on conflict by recomputing from current enabled checks. If
`journal_add_check`'s workflow update fails after its SQL commit, the next
`journal_add_check` call or package plan shows the difference and repairs it.

`journal_setup` is retired: the skill instructions point to the Journal app for
setup and reconfiguration; `journal_migrate`, `journal_add_check` and
`journal_export` remain.

## Not in v1

Upload or import of packages, instance catalog sharing, store.cognis.run,
federation, MCP server contributions (HTTP and stdio), credentials in config,
package-shipped planner code, `requires_cognis` enforcement, Family tree and
Pulse packages.
