<script lang="ts">
  import Plus from 'lucide-svelte/icons/plus';
  import Trash2 from 'lucide-svelte/icons/trash-2';
  import { profileOptionsForAgent } from '$lib/agents';
  import AgentSelect from '$lib/components/AgentSelect.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import Input from '$lib/components/ui/Input.svelte';
  import { cronHint, defaultValue, isNullable, looksLikeCron, primaryType, withField, type SchemaChoices } from '$lib/packages';
  import { localTimezone, timezoneOptions } from '$lib/timezones';
  import type { CredentialMetadata, PackageConfigSchema } from '$lib/types/api';
  import ArtifactPicker from './ArtifactPicker.svelte';
  import NewCredential from './NewCredential.svelte';
  import SchemaField from './SchemaField.svelte';

  let { schema, value, path, name, required = false, errors, choices, locked = false, bare = false, agentId = '', onchange }: {
    schema: PackageConfigSchema;
    value: unknown;
    /** Dotted path from the config root, matching server error paths. */
    path: string;
    name: string;
    required?: boolean;
    errors: Record<string, string>;
    choices: SchemaChoices;
    /** Fields marked create-only are read-only once the configuration exists. */
    locked?: boolean;
    /** An array item is titled by its own header, so its object skips the group heading. */
    bare?: boolean;
    /** For a profile field: the agent chosen in the field it belongs to. */
    agentId?: string;
    onchange: (next: unknown) => void;
  } = $props();

  const type = $derived(primaryType(schema));
  const widget = $derived(schema['x-cognis']);
  const fieldId = $derived(`cfg-${path.replace(/[^a-zA-Z0-9]+/g, '-')}`);
  const label = $derived(schema.title ?? name);
  const error = $derived(errors[path]);
  const readOnly = $derived(locked && schema['x-cognis-create-only'] === true);
  const text = $derived(typeof value === 'string' ? value : value == null ? '' : String(value));
  const items = $derived(Array.isArray(value) ? value : []);
  const enabled = $derived(value !== null && value !== undefined);
  const multiChoice = $derived(type === 'array' && schema.items?.enum !== undefined);
  const group = $derived(type === 'object' || type === 'array' ? !multiChoice : false);
  const freeObject = $derived(type === 'object' && !schema.properties);
  let jsonText = $state<string | null>(null);
  let jsonError = $state('');
  // Credentials saved from this field, listed until the form's own list is read again.
  let saved = $state<CredentialMetadata[]>([]);
  let entering = $state(false);
  const integrationChoices = $derived(choices.integrations?.[schema['x-cognis-capability'] ?? ''] ?? []);

  function commitNumber(raw: string): void {
    if (raw === '') return onchange(undefined);
    const parsed = type === 'integer' ? Number.parseInt(raw, 10) : Number(raw);
    onchange(Number.isNaN(parsed) ? raw : parsed);
  }

  function commitJson(raw: string): void {
    jsonText = raw;
    try {
      const parsed = raw.trim() ? JSON.parse(raw) : {};
      if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) throw new Error('not an object');
      jsonError = '';
      onchange(parsed);
    } catch {
      jsonError = 'Enter a JSON object.';
    }
  }

  function toggleChoice(option: string | number | boolean, on: boolean): void {
    const next = on ? [...items, option] : items.filter((item) => item !== option);
    const order = schema.items?.enum ?? [];
    onchange(next.sort((a, b) => order.indexOf(a) - order.indexOf(b)));
  }

  function setChild(key: string, next: unknown): void {
    const base = value && typeof value === 'object' && !Array.isArray(value) ? value as Record<string, unknown> : {};
    onchange(withField(schema, base, key, next));
  }

  function setItem(index: number, next: unknown): void {
    onchange(items.map((item, at) => (at === index ? next : item)));
  }
</script>

<div class="min-w-0 space-y-1" data-field={path}>
  {#if group && bare}
    <!-- The item header above names it. -->
  {:else if group}
    {#if isNullable(schema) || !required && schema.default === null}
      <div class="flex items-center justify-between gap-3">
        <span class="text-sm font-medium text-foreground">{label}</span>
        <label class="flex items-center gap-2 text-sm text-secondary">
          <input type="checkbox" checked={enabled} disabled={readOnly}
            onchange={(event) => onchange(event.currentTarget.checked ? defaultValue({ ...schema, default: undefined, type: type as PackageConfigSchema['type'] }, !locked) : null)} />
          Enabled
        </label>
      </div>
    {:else}
      <p class="text-sm font-medium text-foreground">{label}</p>
    {/if}
    {#if schema.description}<p class="text-xs text-muted">{schema.description}</p>{/if}
  {:else}
    <label for={fieldId} class="text-sm font-medium text-foreground">{label}{#if required}<span class="text-danger" aria-hidden="true"> *</span>{/if}</label>
    {#if schema.description}<p id={`${fieldId}-hint`} class="text-xs text-muted">{schema.description}</p>{/if}
  {/if}

  {#if type === 'object' && enabled && !freeObject}
    <div class="min-w-0 space-y-3 border-l border-separator pl-3">
      {#each Object.entries(schema.properties ?? {}) as [key, child] (key)}
        <SchemaField schema={child} name={key} path={`${path}.${key}`} value={(value as Record<string, unknown>)[key]}
          required={schema.required?.includes(key) ?? false} {errors} {choices} {locked}
          agentId={(value as Record<string, unknown>)[child['x-cognis-profile-of'] ?? ''] as string | undefined} onchange={(next) => setChild(key, next)} />
      {/each}
    </div>
  {:else if freeObject && enabled}
    <textarea id={fieldId} rows="3" disabled={readOnly} aria-invalid={error || jsonError ? 'true' : undefined}
      class="w-full rounded-xl border border-control-border bg-inset px-3 py-2 font-mono text-sm text-foreground"
      value={jsonText ?? JSON.stringify(value ?? {}, null, 2)} oninput={(event) => commitJson(event.currentTarget.value)}></textarea>
    {#if jsonError}<p class="text-xs text-danger" role="alert">{jsonError}</p>{/if}
  {:else if multiChoice}
    <div class="flex flex-wrap gap-3" role="group" aria-labelledby={`${fieldId}-hint`}>
      {#each schema.items?.enum ?? [] as option (option)}
        <label class="flex items-center gap-1.5 text-sm text-secondary">
          <input type="checkbox" checked={items.includes(option)} disabled={readOnly}
            onchange={(event) => toggleChoice(option, event.currentTarget.checked)} />
          {option}
        </label>
      {/each}
    </div>
  {:else if type === 'array' && schema.items}
    <ul class="space-y-3">
      {#each items as item, index (index)}
        <li class="min-w-0 space-y-2 rounded-xl border border-separator p-3">
          <div class="flex items-center justify-between gap-2">
            <span class="text-xs font-medium text-muted">{label} {index + 1}</span>
            <Button variant="ghost" size="sm" aria-label={`Remove ${label} ${index + 1}`} disabled={readOnly}
              onclick={() => onchange(items.filter((_, at) => at !== index))}><Trash2 size={14} aria-hidden="true" /></Button>
          </div>
          <SchemaField schema={schema.items} name={`${label} ${index + 1}`} path={`${path}.${index}`} value={item} {errors} {choices} {locked} bare
            onchange={(next) => setItem(index, next)} />
        </li>
      {/each}
    </ul>
    <Button variant="secondary" size="sm" class="gap-1.5" disabled={readOnly}
      onclick={() => onchange([...items, defaultValue(schema.items!) ?? (primaryType(schema.items!) === 'string' ? '' : undefined)])}>
      <Plus size={14} aria-hidden="true" />Add {schema.items.title ?? label}
    </Button>
  {:else if widget === 'agent'}
    <AgentSelect id={fieldId} agents={choices.agents} value={text} disabled={readOnly} onchange={(next) => onchange(next)} />
  {:else if widget === 'agent_profile'}
    {@const profiles = profileOptionsForAgent(choices.agents.find((agent) => agent.agent_id === agentId) ?? null)}
    <select id={fieldId} value={text} disabled={readOnly || !agentId} aria-invalid={error ? 'true' : undefined}
      class="w-full rounded-xl border border-control-border bg-canvas/80 px-3 py-2 text-sm text-foreground"
      onchange={(event) => onchange(event.currentTarget.value)}>
      <option value="">The agent’s own setting</option>
      {#if text && !profiles.some((profile) => profile.profileId === text)}<option value={text}>{text} (not available)</option>{/if}
      {#each profiles as profile (profile.profileId)}<option value={profile.profileId}>{profile.label}</option>{/each}
    </select>
  {:else if widget === 'artifact'}
    <ArtifactPicker id={fieldId} value={text} mimeType={schema['x-cognis-filter']?.mime_type} invalid={Boolean(error)} onchange={(next) => onchange(next)} />
  {:else if widget === 'timezone'}
    <select id={fieldId} value={text} disabled={readOnly} aria-invalid={error ? 'true' : undefined}
      class="w-full rounded-xl border border-control-border bg-canvas/80 px-3 py-2 text-sm text-foreground"
      onchange={(event) => onchange(event.currentTarget.value || undefined)}>
      {#if !required}<option value="">Not set</option>{:else if !text}<option value="">Select…</option>{/if}
      {#each text && !timezoneOptions.includes(text) ? [text, ...timezoneOptions] : timezoneOptions as zone (zone)}
        <option value={zone}>{zone}{zone === localTimezone ? ' (local)' : ''}</option>
      {/each}
    </select>
  {:else if widget === 'integration'}
    <select id={fieldId} value={text} disabled={readOnly} aria-invalid={error ? 'true' : undefined} data-testid="integration-select"
      class="w-full rounded-xl border border-control-border bg-canvas/80 px-3 py-2 text-sm text-foreground"
      onchange={(event) => onchange(event.currentTarget.value || undefined)}>
      <option value="">{integrationChoices.length === 1 ? `Automatic (${integrationChoices[0].title})` : integrationChoices.length ? 'Choose a connection…' : 'No connection yet'}</option>
      {#each integrationChoices as item (item.configuration_id)}<option value={item.configuration_id}>{item.title}</option>{/each}
    </select>
    {#if !integrationChoices.length}
      <p class="text-xs text-muted">Set up a connection under Integrations in Apps. Until then the app uses its agent's own tools.</p>
    {/if}
  {:else if widget === 'executor' || widget === 'project' || widget === 'credential'}
    {@const options = widget === 'executor' ? choices.executors.map((item) => [item.executor_id, item.name])
      : widget === 'project' ? choices.projects.map((item) => [item.project_id, item.name])
      : [...choices.credentials, ...saved.filter((item) => !choices.credentials.some((known) => known.credential_id === item.credential_id))]
        .map((item) => [item.credential_id, item.label])}
    <div class="flex min-w-0 items-center gap-2">
      <select id={fieldId} value={text} disabled={readOnly} aria-invalid={error ? 'true' : undefined}
        class="w-full min-w-0 rounded-xl border border-control-border bg-canvas/80 px-3 py-2 text-sm text-foreground"
        onchange={(event) => onchange(event.currentTarget.value || undefined)}>
        <option value="">{required ? 'Select…' : 'None'}</option>
        {#each options as [optionValue, optionLabel] (optionValue)}<option value={optionValue}>{optionLabel}</option>{/each}
      </select>
      {#if widget === 'credential' && !readOnly}
        <Button variant="secondary" size="sm" onclick={() => { entering = true; }}>New…</Button>
      {/if}
    </div>
    {#if entering}
      <NewCredential {label} suggestedName={label} onClose={() => { entering = false; }}
        onsaved={(credential) => { saved = [...saved, credential]; entering = false; onchange(credential.credential_id); }} />
    {/if}
  {:else if type === 'boolean'}
    <label class="flex items-center gap-2 text-sm text-secondary">
      <input id={fieldId} type="checkbox" checked={value === true} disabled={readOnly} onchange={(event) => onchange(event.currentTarget.checked)} />
      {schema.title ? 'On' : label}
    </label>
  {:else if schema.enum}
    <select id={fieldId} value={text} disabled={readOnly} aria-invalid={error ? 'true' : undefined}
      class="w-full rounded-xl border border-control-border bg-canvas/80 px-3 py-2 text-sm text-foreground"
      onchange={(event) => onchange(type === 'integer' || type === 'number' ? Number(event.currentTarget.value) : event.currentTarget.value)}>
      {#if !required}<option value="">None</option>{/if}
      {#each schema.enum as option (option)}<option value={String(option)}>{option}</option>{/each}
    </select>
  {:else if type === 'integer' || type === 'number'}
    <Input id={fieldId} type="number" value={text} disabled={readOnly} aria-invalid={error ? 'true' : undefined}
      oninput={(event: Event) => commitNumber((event.currentTarget as HTMLInputElement).value)} />
  {:else if schema['x-cognis-agent'] || (schema.maxLength ?? 0) > 200}
    <textarea id={fieldId} rows="4" disabled={readOnly} aria-invalid={error ? 'true' : undefined} maxlength={schema.maxLength}
      class="w-full rounded-xl border border-control-border bg-inset px-3 py-2 text-sm text-foreground"
      value={text} oninput={(event) => onchange(event.currentTarget.value)}></textarea>
  {:else}
    <Input id={fieldId} value={text} disabled={readOnly} maxlength={schema.maxLength} aria-invalid={error ? 'true' : undefined}
      oninput={(event: Event) => onchange((event.currentTarget as HTMLInputElement).value)} />
    {#if widget === 'cron' && text && !looksLikeCron(text)}<p class="text-xs text-warning">{cronHint}</p>
    {:else if widget === 'cron'}<p class="text-xs text-muted">{cronHint}</p>{/if}
  {/if}

  {#if readOnly}<p class="text-xs text-muted">Set when the app was created.</p>{/if}
  {#if schema['x-cognis-agent']}<p class="text-xs text-info">This field needs judgment. Continue with an agent to fill it in.</p>{/if}
  {#if error}<p class="text-xs text-danger" role="alert" data-testid="field-error">{error}</p>{/if}
</div>
