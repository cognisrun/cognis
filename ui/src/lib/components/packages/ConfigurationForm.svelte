<script lang="ts">
  import { untrack } from 'svelte';
  import { api } from '$lib/api/client';
  import Button from '$lib/components/ui/Button.svelte';
  import { agentValues, compactConfig, dropUnusableAgents, initialConfig, planFailure, validateConfig } from '$lib/packages';
  import type { PackageConfigSchema, PackagePlan, PackagePlanRequest } from '$lib/types/api';
  import ContinueWithAgent from './ContinueWithAgent.svelte';
  import ProjectChoice, { type ProjectState } from './ProjectChoice.svelte';
  import SchemaForm from './SchemaForm.svelte';

  /** The Configure form: new setup of a package, or the settings of an existing configuration. */
  let { packageId, schema, agentBrief, configurationId = null, current, projectId = null, projectLocked = false, submitLabel = 'Review changes', onPlan }: {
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
  <ProjectChoice value={projectId} locked={projectLocked || configurationId !== null} disabled={busy} onchange={projectChosen} />
  <SchemaForm {schema} value={values} {errors} locked={configurationId !== null} {agentIds} agentsPending={projectStatus === 'loading'} onchange={edited} />
  {#if message}<p class="text-sm text-danger" role="alert">{message}</p>{/if}
  <div class="flex flex-wrap items-center gap-2">
    <Button type="submit" disabled={busy || !mayPlan}>{busy ? 'Planning…' : submitLabel}</Button>
    {#if offersAgent}<ContinueWithAgent {packageId} {configurationId} projectId={project} brief={agentBrief} {values} />{/if}
  </div>
</form>
