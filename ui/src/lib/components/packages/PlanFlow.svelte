<script lang="ts">
  import { onMount } from 'svelte';
  import { api } from '$lib/api/client';
  import Button from '$lib/components/ui/Button.svelte';
  import { forConfiguration, planFailure } from '$lib/packages';
  import type { PackageConfigurationDetail, PackageDetail, PackagePlan, PackagePlanRequest, PackagePlanResult } from '$lib/types/api';
  import AdoptForm from './AdoptForm.svelte';
  import ConfigurationForm from './ConfigurationForm.svelte';
  import PlanReview from './PlanReview.svelte';

  /** Form, plan and Review for one change: set up, adopt, change settings or remove. */
  let { kind, detail, configuration = null, projectId = null, onClose, onApplied }: {
    kind: 'setup' | 'adopt' | 'settings' | 'remove' | 'approve';
    detail: PackageDetail;
    configuration?: PackageConfigurationDetail | null;
    /** A new setup starts in this project, and the project cannot be changed. */
    projectId?: string | null;
    onClose: () => void;
    onApplied?: (result: PackagePlanResult) => void;
  } = $props();

  let plan = $state.raw<PackagePlan | null>(null);
  // What produced the plan, so Plan again keeps the owner's entries.
  let request = $state.raw<PackagePlanRequest | null>(null);
  let error = $state('');
  let planning = $state(false);
  // Remove only: also move the app's documents and data to Trash. Off unless the person asks.
  let trashData = $state(false);
  let applied = $state(false);
  // An app keeps the project it was set up in; a new setup may be started from a project page.
  const appProject = $derived(configuration ? configuration.project_id : projectId);

  async function planExisting(): Promise<void> {
    if (!configuration || planning) return;
    planning = true; error = '';
    try {
      request = kind === 'approve'
        ? { package_id: detail.id, configuration_id: configuration.id, action: 'configure', config: configuration.config }
        : { package_id: detail.id, configuration_id: configuration.id, action: 'remove', ...(trashData ? { trash_data: true } : {}) };
      plan = await api.packages.createPlan(request);
    } catch (caught) {
      error = `Planning the ${kind === 'approve' ? 'approval' : 'removal'} failed: ${planFailure(caught).message}`;
    } finally {
      planning = false;
    }
  }

  function planned(next: PackagePlan, from: PackagePlanRequest): void {
    request = from;
    plan = next;
  }

  onMount(() => {
    if (kind === 'remove' || kind === 'approve') void planExisting();
  });
</script>

<div class="min-w-0 space-y-4" data-testid="plan-flow" data-kind={kind}>
  {#if kind === 'remove' && !applied}
    <label class="flex items-center gap-2 text-sm text-foreground">
      <input type="checkbox" bind:checked={trashData} disabled={planning} onchange={() => { plan = null; void planExisting(); }}
        data-testid="trash-data" />
      Also delete app data (moved to Trash)
    </label>
  {/if}
  {#if plan}
    {#key plan.plan_id}
      <PlanReview {plan} {request} onApplied={(result) => { applied = true; onApplied?.(result); }} onDiscarded={onClose}
        onReplan={kind === 'adopt' ? () => { plan = null; } : undefined} />
    {/key}
  {:else if kind === 'remove' || kind === 'approve'}
    {#if error}
      <p class="text-sm text-danger" role="alert">{error}</p>
      <Button variant="secondary" size="sm" onclick={() => void planExisting()}>Retry</Button>
    {:else}
      <p class="text-sm text-muted" role="status">{kind === 'approve' ? 'Preparing approval…' : 'Planning the removal…'}</p>
    {/if}
  {:else if kind === 'adopt' && detail.adopt_inputs}
    <AdoptForm packageId={detail.id} inputs={detail.adopt_inputs} initial={request?.adopt} projectId={request?.project_id ?? appProject}
      projectLocked={projectId !== null} onPlan={planned} />
  {:else}
    <ConfigurationForm packageId={detail.id} schema={detail.config_schema} agentBrief={detail.agent_brief}
      configurationId={configuration?.id ?? null} current={configuration?.config} projectId={appProject} projectLocked={appProject !== null && (projectId !== null || configuration !== null)}
      submitLabel={kind === 'settings' ? 'Review changes' : 'Review setup'} integrationChoices={detail.integration_choices ?? {}}
      signIn={detail.sign_in ?? null} onPlan={planned} />
  {/if}
  <Button variant="ghost" size="sm" onclick={onClose}>Close</Button>
</div>
