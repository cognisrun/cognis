<script lang="ts">
  import { untrack } from 'svelte';
  import { api } from '$lib/api/client';
  import Button from '$lib/components/ui/Button.svelte';
  import { agentValues, compactConfig, dropUnusableAgents, initialConfig, planFailure, validateConfig } from '$lib/packages';
  import type { PackageConfigSchema, PackageIntegrationChoice, PackagePlan, PackagePlanRequest, PackageSignIn } from '$lib/types/api';
  import ContinueWithAgent from './ContinueWithAgent.svelte';
  import SignInSetup from './SignInSetup.svelte';
  import ProjectChoice, { type ProjectState } from './ProjectChoice.svelte';
  import SchemaForm from './SchemaForm.svelte';

  /** The Configure form: new setup of a package, or the settings of an existing configuration. */
  let { packageId, schema, agentBrief, configurationId = null, current, projectId = null, projectLocked = false, submitLabel = 'Review changes', integrationChoices = {}, signIn = null, onPlan }: {
    packageId: string;
    schema: PackageConfigSchema;
    agentBrief: string | null;
    configurationId?: string | null;
    /** Saved config of an existing configuration. */
    current?: Record<string, unknown>;
    /** The project the app lives in, or the one a new setup starts in. */
    projectId?: string | null;
    /** The project cannot be changed: the setup started from the project, or the app exists. */
    projectLocked?: boolean;
    submitLabel?: string;
    /** An app's requirements: the person's integrations that can fill each one. */
    integrationChoices?: Record<string, PackageIntegrationChoice[]>;
    /** An integration that signs in with the person's own OAuth client: how this instance does it. */
    signIn?: PackageSignIn | null;
    onPlan: (plan: PackagePlan, request: PackagePlanRequest) => void;
  } = $props();

  let values = $state<Record<string, unknown>>(untrack(() => initialConfig(schema, current)));
  let errors = $state<Record<string, string>>({});
  let message = $state('');
  let busy = $state(false);
  let project = $state<string | null>(untrack(() => projectId));
  // Until the project's agents are read, no agent can be chosen and nothing can be planned: the form never plans
  // for a project other than the one it shows, nor offers the agents of the previous one.
  let projectStatus = $state<ProjectState['status']>(untrack(() => (projectId ? 'loading' : 'ready')));
  let agentIds = $state<ReadonlySet<string> | null>(untrack(() => (projectId ? new Set<string>() : null)));
  // An existing app's saved agents stay listed and untouched; the server tells which of them the project no longer allows.
  const saved = untrack(() => (configurationId ? agentValues(schema, current) : []));
  const readers = $derived(schema.properties?.sources?.['x-cognis-readers']);
  const writer = $derived(!project && readers ? agentValues(schema, values)[0] : null);
  const inventory = $derived(writer ? Promise.all([api.agents.effectiveTools(writer), api.packages.configurations()]) : null);
  const sources = $derived(values.sources as Record<string,unknown> | undefined);
  const czech = $derived(values.language === 'cs');
  const sourceNames: Record<string, string> = {
    Calendar: 'Kalendář', 'Email highlights': 'Důležité e-maily', Tasks: 'Úkoly',
    Weather: 'Počasí', 'Markets / FX': 'Trhy a kurzy', News: 'Zprávy', Journal: 'Deník'
  };
  const mayPlan = $derived(projectStatus === 'ready' || (configurationId !== null && projectStatus === 'failed'));
  const offersAgent = $derived(JSON.stringify(schema).includes('"x-cognis-agent":true'));

  // After a failed submit, fixed fields stop showing their error as soon as they are edited.
  function edited(next: Record<string, unknown>): void {
    values = next;
    if (!Object.keys(errors).length) return;
    errors = validateConfig(schema, next);
    if (!Object.keys(errors).length) message = '';
  }

  function projectChosen(next: ProjectState): void {
    project = next.projectId;
    projectStatus = next.status;
    if (next.projectId === null) agentIds = null;
    else if (next.agents) agentIds = new Set([...next.agents, ...saved]);
    // Until the project's agents are known, only an existing app's saved agents are listed, never every agent.
    else agentIds = new Set(saved);
    // In a new setup, a choice the project does not allow is cleared, so the form asks for it again instead of hiding it.
    if (next.agents && !configurationId) values = dropUnusableAgents(schema, values, next.agents);
    errors = {};
  }

  async function submit(event: Event): Promise<void> {
    event.preventDefault();
    if (busy || !mayPlan) return;
    message = '';
    const found = validateConfig(schema, values);
    errors = found;
    if (Object.keys(found).length) { message = 'Fix the highlighted fields.'; return; }
    busy = true;
    try {
      const request: PackagePlanRequest = {
        package_id: packageId,
        // An existing app keeps its project; only a new setup names one.
        ...(configurationId ? { configuration_id: configurationId } : project ? { project_id: project } : {}),
        action: 'configure',
        config: compactConfig(values) as Record<string, unknown>,
      };
      onPlan(await api.packages.createPlan(request), request);
    } catch (caught) {
      const failure = planFailure(caught);
      errors = { ...failure.fields, ...(failure.general.length ? { '': failure.general.join(' ') } : {}) };
      message = failure.standalone ? failure.message
        : Object.keys(failure.fields).length || failure.general.length ? 'The server rejected some values.'
          : `Planning failed: ${failure.message}`;
    } finally {
      busy = false;
    }
  }
</script>

<form class="min-w-0 space-y-5" onsubmit={submit} aria-label="Configure" novalidate>
  {#if signIn}<SignInSetup {signIn} />{/if}
  <ProjectChoice value={projectId} locked={projectLocked || configurationId !== null} disabled={busy} onchange={projectChosen} />
  <SchemaForm {schema} value={values} {errors} locked={configurationId !== null} {agentIds} agentsPending={projectStatus === 'loading'} integrations={integrationChoices} onchange={edited} />
  {#if inventory}
    <section class="space-y-1 text-sm" aria-live="polite">
      <strong>{czech ? 'Dostupné zdroje autora' : 'Writer source access'}</strong>
      {#await inventory}
        <p>{czech ? 'Ověřuji nástroje…' : 'Checking tools…'}</p>
      {:then [result, apps]}
        {@const enabled = result.live_state.tools.filter(tool => tool.enabled)}
        {@const ids = new Set(enabled.map(tool => tool.tool_id))}
        {#each Object.entries(readers ?? {}) as [label, reader]}
          {@const installed = reader.package && apps.filter(app => app.package_id === reader.package && !app.project_id && app.status === 'active').length === 1}
          {@const urls = reader.urls && sources?.[reader.urls]}
          {@const builtin = reader.builtin && ids.has(`builtin:${reader.builtin}`) && (!reader.requires || ids.has(`builtin:${reader.requires}`)) && (!reader.urls || (Array.isArray(urls) && urls.some(url => typeof url === 'string' && /^https:\/\/[^\s]+$/.test(url))))}
          {@const mcp = reader.mcp_tool && reader.server && enabled.filter(t => t.tool_id === `mcp:${t.source.server_id}:${reader.mcp_tool}` && t.source.server_name?.toLowerCase().includes(reader.server!.replace(/^\*|\*$/g,'').toLowerCase())).length === 1}
          {@const available = installed || builtin || mcp}
          <div class="flex justify-between gap-2 py-1">
            <span>{czech ? sourceNames[label] ?? label : label}</span>
            <span class:text-secondary={!available}>
              {available ? (czech ? '✓ Dostupné' : '✓ Available') : (czech ? 'Nepřipojeno' : 'Not connected')}
            </span>
          </div>
        {/each}
        <p class="text-secondary">{czech ? 'Kontrola ověřuje nástroje a aplikace, ne přihlašovací údaje. Dostupné zdroje se nezapínají automaticky.' : 'This checks tools and apps, not credentials. Available sources are not automatically enabled.'}</p>
      {:catch}
        <p>Access unknown / Přístup se nepodařilo ověřit</p>
      {/await}
    </section>
  {/if}
  {#if message}<p class="text-sm text-danger" role="alert">{message}</p>{/if}
  <div class="flex flex-wrap items-center gap-2">
    <Button type="submit" disabled={busy || !mayPlan}>{busy ? 'Planning…' : submitLabel}</Button>
    {#if offersAgent}<ContinueWithAgent {packageId} {configurationId} projectId={project} brief={agentBrief} {values} />{/if}
  </div>
</form>
