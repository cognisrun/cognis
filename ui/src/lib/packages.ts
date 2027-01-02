import { libraryHref } from '$lib/library';
import { APP_LAUNCH_MARKER, documentLink } from '$lib/share-links';
import type {
  Agent,
  PackageConfigurationDetail,
  CredentialMetadata,
  ExecutorConfig,
  PackageAdoptCandidate,
  PackageConfigSchema,
  PackageConfigurationSummary,
  PackageIntegrationChoice,
  PackageHealthIssue,
  PackageConfigurationStatus,
  PackageLedgerResource,
  PackagePlan,
  PackagePlanOperation,
  PackagePlanRequest,
  PackageResourceOverview,
  Project,
} from '$lib/types/api';

import { localTimezone } from '$lib/timezones';

type Json = Record<string, unknown>;

/** Config values are JSON; this also copies reactive proxies, which structuredClone rejects. */
const cloneJson = <T,>(value: T): T => (value === undefined ? value : JSON.parse(JSON.stringify(value)) as T);

/** Server text shown to the user: one bounded line, never a long upstream body. */
export function safeText(value: unknown, max = 240): string {
  const text = String(value ?? '').replace(/\s+/g, ' ').trim();
  return text.length > max ? `${text.slice(0, max - 1)}…` : text;
}

const accentTones: Record<string, string> = {
  amber: 'bg-warning-subtle text-warning', orange: 'bg-warning-subtle text-warning', yellow: 'bg-warning-subtle text-warning',
  red: 'bg-danger-subtle text-danger', rose: 'bg-danger-subtle text-danger', pink: 'bg-danger-subtle text-danger',
  green: 'bg-success-subtle text-success', lime: 'bg-success-subtle text-success', teal: 'bg-success-subtle text-success',
  blue: 'bg-info-subtle text-info', sky: 'bg-info-subtle text-info', cyan: 'bg-info-subtle text-info',
};

/** Token classes for an app tile from its accent name; unknown names use the product accent. */
export function accentClass(accent: string | null | undefined): string {
  return (accent && accentTones[accent.toLowerCase()]) || 'bg-accent-subtle text-accent';
}

/** Icon id for the shared project glyph: bundled ids as they are, other names from the lucide pack. */
export function packageIconId(icon: { name?: string | null } | null | undefined): string {
  const name = icon?.name;
  if (!name) return 'cognis';
  return ['cognis', 'suitcase', 'house', 'briefcase', 'code', 'heart', 'book', 'lightbulb', 'plane', 'wrench', 'graduation', 'mountain', 'palette'].includes(name)
    ? name : `lucide:${name}`;
}

/** Where tapping an app goes: its entry document in the document viewer (newest revision), else its app page. */
export function appLaunchHref(app: { id: string; entry: { id: string } | null }): string {
  return app.entry ? `${documentLink(app.entry.id)}?${APP_LAUNCH_MARKER.name}=${APP_LAUNCH_MARKER.value}` : appDetailsHref(app.id);
}

export const appDetailsHref = (configurationId: string): string => `/apps/${encodeURIComponent(configurationId)}`;

/** Who may set up an app in a project: members and above; viewers only read. */
export function canSetUpInProject(project: Pick<Project, 'caller_role' | 'status'>): boolean {
  return project.status === 'active' && (project.caller_role === 'owner' || project.caller_role === 'manager' || project.caller_role === 'member');
}

/** The line a reader sees under an app they can look at but not change. */
export function managedByText(app: Pick<PackageConfigurationSummary, 'owner_email' | 'owner_name' | 'can_manage'>): string | null {
  return app.can_manage ? null : `Managed by ${app.owner_name || app.owner_email}`;
}

export function configurationNeedsAttention(status: PackageConfigurationStatus): boolean {
  return status === 'needs_attention';
}

// --- Health ---------------------------------------------------------------------

export type HealthAction = { kind: 'link'; label: string; href: string } | { kind: 'replan'; label: string };

/** What the owner can do about one health issue: open what failed, or plan the change again to repair it. */
export function healthActions(issue: PackageHealthIssue, canChange: boolean, canOpenSchedules = true): HealthAction[] {
  const actions: HealthAction[] = [];
  if (issue.task_id) actions.push({ kind: 'link', label: 'Open task', href: `/tasks/${encodeURIComponent(issue.task_id)}` });
  // A schedule belongs to the person who set the app up: nobody else can open it.
  if (issue.schedule_id && canOpenSchedules) actions.push({ kind: 'link', label: 'Open schedule', href: `/schedules/${encodeURIComponent(issue.schedule_id)}` });
  if (canChange && (issue.code === 'apply_failed' || issue.code === 'resource_missing')) actions.push({ kind: 'replan', label: 'Plan again' });
  return actions;
}

// --- Plan presentation -----------------------------------------------------

/** `{"$new": key, slice, prefix, suffix}`; `suffix` is itself a placeholder when several created IDs meet in one string. */
export interface NewPlaceholder { $new: string; slice?: [number, number] | null; prefix?: string; suffix?: string | NewPlaceholder }

function isPlaceholder(value: unknown): value is NewPlaceholder {
  return typeof value === 'object' && value !== null && !Array.isArray(value) && typeof (value as Json).$new === 'string';
}

/** `journal-collect-<new journal>` for a typed `$new` placeholder. */
export function placeholderText(value: NewPlaceholder): string {
  const suffix = isPlaceholder(value.suffix) ? placeholderText(value.suffix) : (value.suffix ?? '');
  return `${value.prefix ?? ''}<new ${value.$new}>${suffix}`;
}

/** Replaces every `$new` placeholder by its readable text, anywhere in a payload. */
export function readablePayload(value: unknown): unknown {
  if (isPlaceholder(value)) return placeholderText(value);
  if (Array.isArray(value)) return value.map(readablePayload);
  if (value && typeof value === 'object') {
    return Object.fromEntries(Object.entries(value as Json).map(([key, item]) => [key, readablePayload(item)]));
  }
  return value;
}

export function formatPlanValue(value: unknown): string {
  const readable = readablePayload(value);
  if (typeof readable === 'string') return readable;
  if (readable === undefined) return '—';
  return JSON.stringify(readable, null, 2);
}

/** What a resource kind is called to people: singular, then plural for group headings. */
const kindLabels: Record<string, [string, string]> = {
  duckdb_artifact: ['Data', 'Data'], data_artifact: ['Data', 'Data'], duckdb_rows: ['Settings', 'Settings'],
  artifact_grant: ['Agent access', 'Agent access'],
  workflow: ['Workflow', 'Workflows'], schedule: ['Schedule', 'Schedules'], rich_document: ['Dashboard', 'Dashboards'],
  package_image: ['Picture', 'Pictures'],
  agent: ['Agent', 'Agents'], hook_assignment: ['Hook', 'Hooks'],
};

/** The agent a template's setup made: its ledger's one agent resource. */
export function templateAgentId(configuration: Pick<PackageConfigurationDetail, 'resources'>): string | null {
  return configuration.resources.find((resource) => resource.kind === 'agent')?.resource_id ?? null;
}
export function kindLabel(kind: string, count = 1): string { return kindLabels[kind]?.[count === 1 ? 0 : 1] ?? kind; }

/** The title of a plan: what it does, from its own action. */
export function planTitle(plan: Pick<PackagePlan, 'action' | 'configuration_id'>): string {
  if (plan.action === 'remove') return 'Remove';
  if (plan.action === 'adopt') return 'Use existing';
  return plan.configuration_id ? 'Change settings' : 'Set up';
}

export interface OperationGroup { kind: string; label: string; operations: PackagePlanOperation[] }

/** Operations by kind in plan order; `noop`s only as a count. */
export function groupOperations(operations: PackagePlanOperation[]): { groups: OperationGroup[]; noopCount: number } {
  const groups = new Map<string, OperationGroup>();
  let noopCount = 0;
  for (const operation of operations) {
    if (operation.action === 'noop') { noopCount += 1; continue; }
    const group = groups.get(operation.kind) ?? { kind: operation.kind, label: kindLabel(operation.kind, 2), operations: [] };
    group.operations.push(operation);
    groups.set(operation.kind, group);
  }
  return { groups: [...groups.values()], noopCount };
}

export const riskLabels: Record<string, string> = {
  deletes: 'Deletes something',
  runs_code: 'Runs programs',
  grants_access: 'Gives agents access',
};

/** Distinct risks of the plan, in first-seen order, with the operations that carry them. */
export function planRisks(operations: PackagePlanOperation[]): { risk: string; label: string; operations: PackagePlanOperation[] }[] {
  const found = new Map<string, PackagePlanOperation[]>();
  for (const operation of operations) {
    if (!operation.risk || operation.action === 'noop') continue;
    found.set(operation.risk, [...(found.get(operation.risk) ?? []), operation]);
  }
  return [...found].map(([risk, items]) => ({ risk, label: riskLabels[risk] ?? risk, operations: items }));
}

export const actionLabels: Record<string, string> = {
  create: 'Create', update: 'Update', delete: 'Delete', adopt: 'Adopt', kept: 'Kept', noop: 'No change', trash: 'To Trash',
};

/** A removal that also moves the app's data to Trash. */
export function trashesData(plan: Pick<PackagePlan, 'action' | 'operations'>): boolean {
  return plan.action === 'remove' && plan.operations.some((operation) => operation.action === 'trash');
}

const CONTENT_KINDS = ['rich_document', 'duckdb_artifact', 'data_artifact', 'package_image'];

/** The one sentence of such a removal: what goes to Trash, and how much stays. */
export function trashSummary(plan: Pick<PackagePlan, 'operations'>): string {
  const count = (items: number, one: string, many: string) => `${items} ${items === 1 ? one : many}`;
  const going = plan.operations.filter((operation) => operation.action === 'trash').length;
  // Documents, data and pictures that stay because something outside the app uses or shares them.
  const staying = plan.operations.filter((operation) => operation.action === 'kept' && CONTENT_KINDS.includes(operation.kind)).length;
  const moves = `${count(going, 'item moves', 'items move')} to Trash, where you can restore ${going === 1 ? 'it' : 'them'} for a while`;
  if (!staying) return `${moves}.`;
  return `${moves}; ${count(staying, 'item stays', 'items stay')} because something else uses or shares ${staying === 1 ? 'it' : 'them'}.`;
}

/** What an operation's machine `detail` code means to the owner; unknown codes show nothing. */
const detailLabels: Record<string, string> = {
  unselected: 'Not managed',
  changed_locally: 'Changed outside the app',
  detached: 'No longer managed',
  in_use: 'Still in use',
  gone: 'Already gone',
  repair_provenance: 'Lets the schedule check again before it runs',
  created: 'Access added by the app',
  upgraded: 'Access raised by the app',
  observed: 'Access was already there',
};
/** Hook assignments share codes with grants, but say what happens to the hook. */
const hookDetailLabels: Record<string, string> = {
  created: 'Turned on by the app',
  enabled: 'Turned on again by the app',
  observed: 'Already on',
  changed_locally: 'You changed it; the app leaves it',
};
export const operationDetailLabel = (detail: string | null | undefined, kind?: string): string | null => {
  if (!detail) return null;
  return (kind === 'hook_assignment' ? hookDetailLabels[detail] : undefined) ?? detailLabels[detail] ?? null;
};

export const operationStatusLabels: Record<string, string> = { running: 'Running', done: 'Done', failed: 'Failed' };

// --- Apps made from a document ------------------------------------------------

/** What a person calls an object an app made from a document adopts. */
const adoptedKindLabels: Record<string, string> = {
  rich_document: 'Document', data_artifact: 'Data file', workflow: 'Workflow', schedule: 'Schedule',
};
export const adoptedKindLabel = (kind: string): string => adoptedKindLabels[kind] ?? kindLabel(kind);

/**
 * The one sentence people read before an app takes their objects in as they are; the same
 * words as the backend's `adoption_summary`, from the objects it lists.
 */
export function adoptionSummary(name: string, objects: { kind: string; title: string }[], existing = false): string {
  const data = objects.filter((item) => item.kind === 'data_artifact').map((item) => item.title);
  const parts = ['your document'];
  if (data.length) parts.push(`its data (${data.join(', ')})`);
  for (const [kind, one, many] of [['workflow', 'workflow', 'workflows'], ['schedule', 'schedule', 'schedules']]) {
    const count = objects.filter((item) => item.kind === kind).length;
    if (count) parts.push(`${count} ${count === 1 ? one : many}`);
  }
  const kept = parts.length === 1 ? parts[0] : `${parts.slice(0, -1).join(', ')} and ${parts[parts.length - 1]}`;
  return `${name} ${existing ? 'gets a new version' : 'becomes an app'}. It keeps ${kept}. Nothing is copied or deleted.`;
}

/** A plan that only adopts the person's objects in place (and lets go of ones it adopted): an app made from a document. */
export function adoptsInPlace(plan: Pick<PackagePlan, 'operations'>): boolean {
  return plan.operations.some((operation) => operation.detail === 'in_place')
    && plan.operations.every((operation) => operation.detail === 'in_place' || (operation.action === 'kept' && operation.detail === 'detached'));
}

/** The short sentences of an in-place plan: what the app keeps, and what it lets go. */
export function inPlaceSummary(plan: Pick<PackagePlan, 'operations'>): string[] {
  const kept = plan.operations.filter((operation) => operation.detail === 'in_place');
  const entry = kept.find((operation) => operation.kind === 'rich_document');
  // A new app only adopts; a new version of one keeps what it had (noop) or lets go (kept).
  const existing = plan.operations.some((operation) => operation.action !== 'adopt');
  const sentences = [adoptionSummary(entry?.title ?? 'The document', kept, existing)];
  const released = plan.operations.filter((operation) => operation.action === 'kept').length;
  if (released) sentences.push(`It lets go of ${released} ${released === 1 ? 'item, which stays' : 'items, which stay'} as before.`);
  return sentences;
}

// --- Resources of a configuration --------------------------------------------

/** Where a ledger resource opens in the app; only kinds with a page of their own link. */
export function resourceHref(resource: Pick<PackageLedgerResource, 'kind' | 'resource_id'>): string | null {
  switch (resource.kind) {
    case 'rich_document': return libraryHref({ kind: 'deliverable', id: resource.resource_id });
    case 'duckdb_artifact':
    case 'data_artifact':
    case 'package_image': return libraryHref({ kind: 'artifact', id: resource.resource_id });
    case 'schedule': return `/schedules/${encodeURIComponent(resource.resource_id)}`;
    default: return null;
  }
}

/** `workflow.handler` → `Handler`: packages that name no title leave the resource key as its title. */
function keyLabel(key: string): string {
  const last = key.split('.').pop() ?? key;
  return last.charAt(0).toUpperCase() + last.slice(1).replace(/_/g, ' ');
}

/**
 * A ledger resource's title: the backend's name for it when it has one; otherwise the
 * package's title, and a repeated resource keeps its instance, e.g. `Handler (agt_1)`.
 */
export function resourceTitle(
  resource: Pick<PackageLedgerResource, 'key' | 'title'>, overview: PackageResourceOverview[] | undefined,
  agentNames?: ReadonlyMap<string, string>,
): string {
  const [, base = resource.key, instance] = /^(.*?)(?:\[(.*)\])?$/.exec(resource.key) ?? [];
  // An instance is an agent: people know it by its name, not its ID. Once the names are known, an agent the
  // person cannot see (a colleague's) is "an agent", never its ID.
  const agent = instance ? (agentNames?.get(instance) ?? (agentNames ? 'an agent' : undefined)) : undefined;
  if (resource.title === resource.key) {
    const named = overview?.find((item) => item.key === base)?.title;
    return `${named && named !== base ? named : keyLabel(base)}${instance ? ` (${agent ?? instance})` : ''}`;
  }
  // The backend's title ends with the ID it was built from; a title someone renamed does not, and stays as it is.
  if (!instance || !agent || !resource.title.endsWith(instance)) return resource.title;
  const before = resource.title.slice(0, -instance.length);
  return before === '' || /[^\p{L}\p{N}]$/u.test(before) ? `${before}${agent}` : resource.title;
}

/** The request that plans a plan's change again from the live state; null for adopt, which needs its inputs. */
export function replanRequestOf(plan: PackagePlan): PackagePlanRequest | null {
  if (plan.action === 'adopt') return null;
  return {
    package_id: plan.package_id, action: plan.action,
    // An existing app keeps its project: only a new setup names one.
    ...(plan.configuration_id ? { configuration_id: plan.configuration_id } : plan.project_id ? { project_id: plan.project_id } : {}),
    ...(plan.action === 'configure' ? { config: plan.config } : {}),
    ...(trashesData(plan) ? { trash_data: true } : {}),
  };
}

/** The same request aimed at an existing app: it inherits the app's project, so it sends none. */
export function forConfiguration(request: PackagePlanRequest, configurationId: string): PackagePlanRequest {
  const { project_id: _project, ...rest } = request;
  return { ...rest, configuration_id: configurationId };
}

// --- Server errors ----------------------------------------------------------

export interface PlanFailure {
  code: string;
  message: string;
  /** Messages by field path, e.g. `handlers.0.cron`. */
  fields: Record<string, string>;
  /** Server-side failures that name no field. */
  general: string[];
  /** The message is a whole sentence for the person, with nothing to add before it. */
  standalone: boolean;
}

function pathKey(raw: unknown): string {
  const parts = Array.isArray(raw) ? raw.map(String) : typeof raw === 'string' ? raw.split(/[/.]/).filter(Boolean) : [];
  // FastAPI reports `body.config.…`; the contract's own paths start inside the config.
  while (parts[0] === 'body' || parts[0] === 'config') parts.shift();
  return parts.join('.');
}

interface ApiErrorParts { code: string; status: number; message: string; details: Json | null }

/** Reads an ApiError by shape, so callers need not import the client. */
function apiErrorParts(error: unknown): ApiErrorParts | null {
  const shaped = error as { code?: unknown; status?: unknown; details?: unknown } | null;
  if (!(error instanceof Error) || typeof shaped?.code !== 'string') return null;
  const details = shaped.details;
  return {
    code: shaped.code, status: typeof shaped.status === 'number' ? shaped.status : 0, message: error.message,
    details: details && typeof details === 'object' ? details as Json : null,
  };
}

const failureTexts: Record<string, string> = {
  plan_stale: 'Things changed since this was prepared.',
  plan_not_pending: 'This is no longer waiting for review.',
  plan_not_found: 'This change no longer exists.',
  package_not_found: 'This app is not installed.',
  configuration_not_found: 'This app no longer exists.',
  configuration_removed: 'This app was removed.',
  configuration_busy: 'A change to this app is being applied.',
  adopt_conflict: 'Another app already manages this.',
  adopt_ambiguous: 'More than one existing item matches.',
  invalid_config: 'Some values were rejected.',
  validation_error: 'Some values were rejected.',
  forbidden: 'Only the owner can do this.',
  project_forbidden: 'You need to be a member of this project to set up an app in it.',
  project_not_found: 'This project is no longer available to you.',
  agent_not_usable_in_project: 'Choose agents that are assigned to this project.',
};

/** Codes whose message reads as a sentence by itself: the form shows it without a lead-in. */
const standaloneCodes = new Set(['project_forbidden', 'project_not_found', 'agent_not_usable_in_project', 'adopt_invalid']);

/** PackageError codes whose server message names what to correct; the backend writes them, one line each. */
const explainedCodes = new Set([
  'adopt_invalid', 'adopt_unsupported', 'invalid_request', 'invalid_manifest_value',
  'resource_invalid', 'resource_conflict', 'resource_missing', 'resource_unavailable',
]);

/** What the user reads for a failed request: UI wording, except the corrective message of a package error. */
function failureMessage(api: ApiErrorParts | null): string {
  if (!api) return 'The request failed.';
  if (failureTexts[api.code]) return failureTexts[api.code];
  if (explainedCodes.has(api.code) && api.status >= 400 && api.status < 500) return safeText(api.message);
  if (api.status === 404) return 'It no longer exists.';
  return `The server could not complete the request (${api.code === 'request_error' ? `status ${api.status || 'unknown'}` : api.code}).`;
}

/** Field errors from a 422 `{error: {details: {errors: [{path|loc, message|msg}]}}}`. */
export function planFailure(error: unknown): PlanFailure {
  const api = apiErrorParts(error);
  const failure: PlanFailure = {
    code: api?.code ?? 'request_error',
    message: failureMessage(api),
    fields: {}, general: [], standalone: api !== null && standaloneCodes.has(api.code),
  };
  // Field messages of a validation response are what the user fixes; other statuses carry none.
  const list = api?.status === 422 && Array.isArray(api.details?.errors) ? api.details.errors as unknown[] : [];
  for (const entry of list) {
    if (!entry || typeof entry !== 'object') continue;
    const item = entry as Json;
    const message = safeText(item.message ?? item.msg ?? 'Invalid value');
    const key = pathKey(item.path ?? item.loc);
    if (key) failure.fields[key] = message;
    else if (!failure.general.length) failure.general.push(failureTexts.invalid_config);
  }
  return failure;
}

/** Candidates per slot from an `adopt_ambiguous` error, or null for any other error. */
export function adoptCandidates(error: unknown): Record<string, PackageAdoptCandidate[]> | null {
  const api = apiErrorParts(error);
  if (api?.code !== 'adopt_ambiguous') return null;
  const candidates = api.details?.candidates;
  if (!candidates || typeof candidates !== 'object' || Array.isArray(candidates)) return null;
  return candidates as Record<string, PackageAdoptCandidate[]>;
}

/** Lists behind the agent, executor, project, credential and integration widgets. */
export interface SchemaChoices {
  agents: Agent[];
  executors: ExecutorConfig[];
  projects: Project[];
  credentials: CredentialMetadata[];
  /** The person's integrations that can fill each requirement of the app, by capability. */
  integrations?: Record<string, PackageIntegrationChoice[]>;
}

// --- Config schema -----------------------------------------------------------

export function schemaTypes(schema: PackageConfigSchema): string[] {
  return ([] as string[]).concat(schema.type ?? []);
}

export const isNullable = (schema: PackageConfigSchema) => schemaTypes(schema).includes('null');

export function primaryType(schema: PackageConfigSchema): string | undefined {
  return schemaTypes(schema).find((type) => type !== 'null') ?? (schema.enum ? 'string' : undefined);
}

/** A blank value for a field the user turns on: defaults applied, no other invention. */
export function defaultValue(schema: PackageConfigSchema, forNew = true): unknown {
  if (schema.default !== undefined) return cloneJson(schema.default);
  // A new configuration starts in the browser's timezone; saved ones keep what they have.
  if (forNew && schema['x-cognis'] === 'timezone') return localTimezone;
  if (primaryType(schema) === 'object') {
    const value: Json = {};
    for (const [key, child] of Object.entries(schema.properties ?? {})) {
      const next = defaultValue(child, forNew);
      if (next !== undefined) value[key] = next;
    }
    return value;
  }
  if (primaryType(schema) === 'array') return [];
  if (primaryType(schema) === 'boolean') return false;
  return undefined;
}

/** Form values for a new configuration, or the saved config with schema defaults filled in. */
export function initialConfig(schema: PackageConfigSchema, current?: Json): Json {
  const base = (defaultValue({ ...schema, type: 'object' }, current === undefined) ?? {}) as Json;
  return current ? { ...base, ...cloneJson(current) } : base;
}

const cronShape = /^\s*\S+(\s+\S+){4,5}\s*$/;
export const cronHint = 'Five fields: minute hour day month weekday, for example 0 7-21 * * *.';
export const looksLikeCron = (value: string) => cronShape.test(value);

/** Client-side checks that save a round trip; the server stays authoritative. */
export function validateConfig(schema: PackageConfigSchema, value: unknown, path = ''): Record<string, string> {
  const errors: Record<string, string> = {};
  const at = (key: string) => (path ? `${path}.${key}` : key);
  const type = primaryType(schema);
  if (type === 'object' && value && typeof value === 'object') {
    for (const [key, child] of Object.entries(schema.properties ?? {})) {
      const item = (value as Json)[key];
      const empty = item === undefined || item === null || item === '';
      if (schema.required?.includes(key) && empty) errors[at(key)] = 'Required.';
      else if (!empty) Object.assign(errors, validateConfig(child, item, at(key)));
    }
  } else if (type === 'array' && Array.isArray(value)) {
    if (schema.minItems && value.length < schema.minItems) errors[path] = `Add at least ${schema.minItems}.`;
    value.forEach((item, index) => { if (schema.items) Object.assign(errors, validateConfig(schema.items, item, `${path}.${index}`)); });
  } else if (type === 'string' && typeof value === 'string') {
    if (schema.maxLength && value.length > schema.maxLength) errors[path] = `At most ${schema.maxLength} characters.`;
    else if (schema.pattern && !new RegExp(schema.pattern).test(value)) errors[path] = 'Use the expected format.';
  }
  return errors;
}

/** Removes blank optional values so the server sees only what the user set. */
export function compactConfig(value: unknown): unknown {
  if (Array.isArray(value)) return value.map(compactConfig);
  if (value && typeof value === 'object') {
    return Object.fromEntries(Object.entries(value as Json)
      .filter(([, item]) => item !== '' && item !== undefined)
      .map(([key, item]) => [key, compactConfig(item)]));
  }
  return value;
}

// --- Continue with agent ------------------------------------------------------

export function agentSeedMessage(input: { packageId: string; configurationId?: string | null; projectId?: string | null; brief: string | null; values: unknown }): string {
  return [
    `Help me finish the configuration of the package ${input.packageId}.`,
    input.brief ? `Setup brief:\n${input.brief.trim()}` : '',
    // An existing configuration keeps its project; only a new setup names one.
    `Package ID: ${input.packageId}${input.configurationId ? `\nConfiguration ID: ${input.configurationId} (change this existing configuration)` : input.projectId ? `\nProject ID: ${input.projectId} (set the app up in this project: pass it as project_id to package_plan, and use only my agents that are assigned to it)` : ''}\nCurrent form values (JSON):\n${JSON.stringify(compactConfig(input.values), null, 2)}`,
    'Complete the configuration with me, fill in the fields that need judgment, and then produce a plan with the package_plan tool. I will review and apply it myself.',
  ].filter(Boolean).join('\n\n');
}

/** An object with one field changed. Another agent has its own profiles, so its chosen profile is cleared. */
export function withField(schema: PackageConfigSchema, value: Json, key: string, next: unknown): Json {
  const changed: Json = { ...value, [key]: next };
  if (schema.properties?.[key]?.['x-cognis'] === 'agent' && next !== value[key]) {
    for (const [name, child] of Object.entries(schema.properties)) if (child['x-cognis-profile-of'] === key) changed[name] = '';
  }
  return changed;
}

/** The config with every agent value outside `allowed` cleared; the form then asks for it again. */
export function dropUnusableAgents<T>(schema: PackageConfigSchema, value: T, allowed: ReadonlySet<string>): T {
  const walk = (node: PackageConfigSchema, current: unknown): unknown => {
    if (node['x-cognis'] === 'agent') return typeof current === 'string' && !allowed.has(current) ? '' : current;
    if (Array.isArray(current) && node.items) return current.map((item) => walk(node.items!, item));
    if (current && typeof current === 'object' && node.properties) {
      return Object.fromEntries(Object.entries(current as Json).map(([key, item]) => [key, node.properties![key] ? walk(node.properties![key], item) : item]));
    }
    return current;
  };
  return walk(schema, value) as T;
}

/** The agent IDs a config holds, wherever the schema puts an agent. */
export function agentValues(schema: PackageConfigSchema, value: unknown): string[] {
  const found: string[] = [];
  const walk = (node: PackageConfigSchema, current: unknown): void => {
    if (node['x-cognis'] === 'agent') { if (typeof current === 'string' && current) found.push(current); return; }
    if (Array.isArray(current) && node.items) current.forEach((item) => walk(node.items!, item));
    else if (current && typeof current === 'object' && node.properties) {
      for (const [key, child] of Object.entries(node.properties)) walk(child, (current as Json)[key]);
    }
  };
  walk(schema, value);
  return found;
}
