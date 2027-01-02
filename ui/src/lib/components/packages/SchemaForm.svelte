<script lang="ts">
  import { api } from '$lib/api/client';
  import { withField, type SchemaChoices } from '$lib/packages';
  import type { Agent, PackageConfigSchema, PackageIntegrationChoice } from '$lib/types/api';
  import SchemaField from './SchemaField.svelte';

  /** Renders a package config schema; widgets load only the lists the schema uses. */
  let { schema, value, errors = {}, locked = false, agentIds = null, agentsPending = false, integrations = {}, onchange }: {
    schema: PackageConfigSchema;
    value: Record<string, unknown>;
    /** Messages by dotted path, from client checks and server 422 responses. */
    errors?: Record<string, string>;
    locked?: boolean;
    /** In a project, only the agents that work in it can be chosen; null lists every agent of the person. */
    agentIds?: ReadonlySet<string> | null;
    /** The project's agents are still being read: say nothing about their absence yet. */
    agentsPending?: boolean;
    /** The person's integrations that can fill each of the app's requirements. */
    integrations?: Record<string, PackageIntegrationChoice[]>;
    onchange: (next: Record<string, unknown>) => void;
  } = $props();

  let choices = $state<SchemaChoices>({ agents: [], executors: [], projects: [], credentials: [] });
  let loadError = $state('');
  const shown = $derived<SchemaChoices>({
    ...choices, integrations,
    ...(agentIds ? { agents: choices.agents.filter((agent) => agentIds.has(agent.agent_id)) } : {})
  });
  const noAgents = $derived(!agentsPending && agentIds !== null && widgetsOf(schema).has('agent') && shown.agents.length === 0 && choices.agents.length > 0);

  function widgetsOf(node: PackageConfigSchema, found = new Set<string>()): Set<string> {
    if (node['x-cognis']) found.add(node['x-cognis']);
    for (const child of Object.values(node.properties ?? {})) widgetsOf(child, found);
    if (node.items) widgetsOf(node.items, found);
    return found;
  }

  $effect(() => {
    const widgets = widgetsOf(schema);
    let cancelled = false;
    loadError = '';
    const load = async <T,>(key: keyof SchemaChoices, wanted: boolean, run: () => Promise<T[]>) => {
      if (!wanted) return;
      try {
        const items = await run();
        if (!cancelled) choices = { ...choices, [key]: items };
      } catch {
        if (!cancelled) loadError = 'Some choices could not be loaded. Reload to retry.';
      }
    };
    void Promise.all([
      load('agents', widgets.has('agent'), async () => (await api.agents.listAll()).filter((agent: Agent) => agent.status === 'active' && agent.agent_type === 'primary')),
      load('executors', widgets.has('executor'), () => api.executor.list()),
      load('projects', widgets.has('project'), () => api.projects.list()),
      load('credentials', widgets.has('credential'), () => api.credentials.list()),
    ]);
    return () => { cancelled = true; };
  });
</script>

<div class="min-w-0 space-y-4" data-testid="schema-form">
  {#each Object.entries(schema.properties ?? {}) as [key, child] (key)}
    <SchemaField schema={child} name={key} path={key} value={value[key]} required={schema.required?.includes(key) ?? false}
      {errors} choices={shown} {locked} agentId={value[child['x-cognis-profile-of'] ?? ''] as string | undefined} onchange={(next) => onchange(withField(schema, value, key, next))} />
  {/each}
  {#if noAgents}<p class="text-xs text-warning" role="status">None of your agents is assigned to this project yet. Add one in the project’s Agents tab, then come back.</p>{/if}
  {#if loadError}<p class="text-xs text-warning" role="alert">{loadError}</p>{/if}
  {#if errors['']}<p class="text-sm text-danger" role="alert">{errors['']}</p>{/if}
</div>
