<script lang="ts">
  import { untrack } from 'svelte';
  import { api } from '$lib/api/client';
  import Badge from '$lib/components/ui/Badge.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import StatusBadge from '$lib/components/ui/StatusBadge.svelte';
  import { auth } from '$lib/stores/auth';
  import {
    actionLabels, adoptedKindLabel, adoptsInPlace, formatPlanValue, groupOperations, inPlaceSummary, operationDetailLabel,
    operationStatusLabels, planFailure, planRisks, planTitle, forConfiguration, replanRequestOf, riskLabels, safeText,
    trashesData, trashSummary,
  } from '$lib/packages';
  import { packageStatusPresentation } from '$lib/status';
  import { formatAbsoluteTime } from '$lib/time';
  import type { PackagePlan, PackagePlanOperation, PackagePlanRequest, PackagePlanResult } from '$lib/types/api';

  /**
   * The Review of a package plan: what will change, what it risks, and the human Apply.
   * Used on the package pages and, through the chat card, for `package_plan` tool results.
   * One instance reviews one plan; hosts key it by plan ID.
   */
  let { plan: initial, request = null, onApplied, onDiscarded, onReplan, updateVersion }: {
    updateVersion?: string;
    plan: PackagePlan;
    /** What re-planning posts; by default the plan's own package, configuration, action and config. */
    request?: PackagePlanRequest | null;
    onApplied?: (result: PackagePlanResult) => void;
    onDiscarded?: () => void;
    /** Replaces the built-in Plan again, for hosts that return to their own form (adoption). */
    onReplan?: () => void;
  } = $props();

  let plan = $state.raw<PackagePlan>(untrack(() => initial));
  let busy = $state(false);
  let error = $state('');
  let expanded = $state<Record<number, boolean>>({});
  let showNoops = $state(false);
  let configOpen = $state(false);
  // An app made from a document: a few sentences and one button; kinds and IDs wait under Details.
  const inPlace = untrack(() => adoptsInPlace(initial));
  const newApp = untrack(() => inPlace && initial.operations.every((operation) => operation.action === 'adopt'));
  // Applying a setup gives it a configuration; its heading must not turn into another action.
  const title = untrack(() => (inPlace ? (newApp ? 'Make this an app' : 'New version of the app') : planTitle(initial)));
  // A removal that deletes the app's data: one sentence, and what goes or stays under Details.
  const trashing = $derived(trashesData(plan));
  const configurationId = $derived(plan.configuration_id);
  const replanRequest = $derived(request ?? replanRequestOf(plan));
  // A failed or interrupted new setup may have created its configuration: planning it again as new
  // could make a second one, so recovery needs the configuration's identity.
  // Nothing was applied to a stale plan, so any change can start over. After a failure only a change of an
  // existing configuration can: an adoption cannot be repeated once it may have claimed its resource.
  const canReplan = $derived(plan.status === 'stale'
    ? Boolean(onReplan || replanRequest)
    : Boolean(replanRequest) && replanRequest!.action !== 'adopt' && (configurationId !== null || replanRequest!.action === 'remove'));

  const grouped = $derived(groupOperations(plan.operations));
  const risks = $derived(planRisks(plan.operations));
  const noops = $derived(plan.operations.filter((operation) => operation.action === 'noop'));
  // Plans are the caller's own; the API names no other owner.
  const owner = $derived($auth.user?.email ?? '—');
  const pending = $derived(plan.status === 'pending');
  const finished = $derived(['applied', 'failed', 'interrupted'].includes(plan.status));

  // Results carry the index of their operation; operations that never started have none.
  const resultOf = (operation: PackagePlanOperation) => plan.operation_results.find((item) => item.index === operation.index);
  const endings: Record<string, string> = { discarded: 'was discarded', expired: 'expired' };

  async function reload(): Promise<void> {
    const id = plan.plan_id;
    const loaded = await api.packages.plan(id);
    if (plan.plan_id === id) plan = loaded;
  }

  async function refresh(): Promise<void> {
    if (busy) return;
    busy = true;
    try { await reload(); } catch { error = 'The plan could not be refreshed.'; } finally { busy = false; }
  }

  export async function apply(): Promise<void> {
    if (busy || !pending) return;
    if (updateVersion && plan.package_version !== updateVersion) {
      error = 'This version changed. Reload the app in the Store to review the update.';
      return;
    }
    busy = true; error = '';
    try {
      const result = await api.packages.applyPlan(plan.plan_id, plan.plan_hash);
      plan = {
        ...plan, status: result.status, operation_results: result.operation_results,
        configuration_id: result.configuration_id ?? plan.configuration_id,
      };
      onApplied?.(result);
    } catch (caught) {
      const failure = planFailure(caught);
      if (failure.code === 'plan_stale') plan = { ...plan, status: 'stale' };
      else if (failure.code === 'plan_not_pending') await reload().catch(() => { error = 'The plan could not be refreshed.'; });
      else error = `Apply failed: ${failure.message}`;
    } finally {
      busy = false;
    }
  }

  async function discard(): Promise<void> {
    if (busy) return;
    busy = true; error = '';
    try {
      plan = await api.packages.discardPlan(plan.plan_id);
      onDiscarded?.();
    } catch (caught) {
      error = `Discard failed: ${planFailure(caught).message}`;
    } finally {
      busy = false;
    }
  }

  /** Plans the same change again from the live state, for a stale, failed or interrupted plan. */
  async function replan(): Promise<void> {
    if (busy || !replanRequest) return;
    busy = true; error = '';
    try {
      const target = configurationId && !replanRequest.configuration_id
        ? forConfiguration(replanRequest, configurationId) : replanRequest;
      plan = await api.packages.createPlan(target);
      expanded = {}; showNoops = false; configOpen = false;
    } catch (caught) {
      error = `Planning again failed: ${planFailure(caught).message}`;
    } finally {
      busy = false;
    }
  }
</script>

<section class="min-w-0 space-y-4" aria-label="Review of changes" data-testid="plan-review" data-plan-status={plan.status}>
  <header class="space-y-2">
    <div class="flex flex-wrap items-center gap-2">
      <h3 class="m-0 text-base font-semibold text-foreground">{title}</h3>
      <StatusBadge status={plan.status} presentation={packageStatusPresentation(plan.status)} />
    </div>
    {#if !inPlace}
      <dl class="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-sm sm:grid-cols-[auto_1fr_auto_1fr]">
        <dt class="text-muted">Version</dt><dd class="text-foreground">{plan.package_version}</dd>
        <dt class="text-muted">Owner</dt><dd class="min-w-0 truncate text-foreground">{owner}</dd>
      </dl>
    {/if}
    {#if plan.applied_by_agent_id}<p class="text-xs text-muted">Applied by an agent.</p>{:else if plan.created_by_agent_id}<p class="text-xs text-muted">Prepared by an agent.</p>{/if}
  </header>

  {#each plan.warnings as warning (warning)}
    <p class="rounded-lg border border-warning-border bg-warning-subtle px-3 py-2 text-sm text-warning" role="status">{warning}</p>
  {/each}

  {#if risks.length}
    <section aria-label="Risks" class="space-y-1">
      <h4 class="m-0 text-sm font-semibold text-foreground">Risks</h4>
      <ul class="space-y-1 text-sm text-secondary">
        {#each risks as item (item.risk)}
          <li><Badge class="border-warning-border bg-warning-subtle text-warning">{item.label}</Badge>
            <span class="ml-1">{item.operations.map((operation) => operation.title).join(', ')}</span></li>
        {/each}
      </ul>
    </section>
  {/if}

  {#if (plan.action !== 'remove' && Object.keys(plan.config).length) || plan.applied_by_agent_id}
    <section aria-label="Configuration" class="space-y-1">
      <Button variant="link" size="inline" class="text-sm font-semibold text-foreground no-underline" aria-expanded={configOpen}
        onclick={() => { configOpen = !configOpen; }}>Technical details for this setup</Button>
      {#if configOpen}
        {#if plan.applied_by_agent_id}<p class="text-xs text-muted">Applied by agent: {plan.applied_by_agent_id}</p>{/if}
        {#if plan.action !== 'remove' && Object.keys(plan.config).length}
          <pre class="max-h-72 overflow-auto rounded-lg bg-inset p-2 text-xs text-secondary" data-testid="plan-config">{formatPlanValue(plan.config)}</pre>
        {/if}
      {/if}
    </section>
  {/if}

  {#if inPlace}
    <div class="space-y-1 text-sm text-foreground" data-testid="adoption-summary">
      {#each inPlaceSummary(plan) as sentence (sentence)}<p class="m-0">{sentence}</p>{/each}
    </div>
    <details class="text-sm" data-testid="adoption-details">
      <summary class="cursor-pointer text-secondary">Details</summary>
      <ul class="mt-2 divide-y divide-separator rounded-xl border border-separator">
        {#each plan.operations as operation (operation.index)}
          {@const result = resultOf(operation)}
          <li class="min-w-0 space-y-0.5 px-3 py-2" data-testid="adopted-object" data-kind={operation.kind}>
            <div class="flex flex-wrap items-baseline gap-x-2">
              <span class="text-xs text-muted">{adoptedKindLabel(operation.kind)}</span>
              <span class="min-w-0 flex-1 font-medium text-foreground [overflow-wrap:anywhere]">{operation.title}</span>
              {#if operation.action === 'kept'}<span class="text-xs text-muted">Let go</span>{/if}
              {#if result}<span class={`text-xs ${result.status === 'failed' ? 'text-danger' : 'text-muted'}`} data-testid="operation-result">{operationStatusLabels[result.status] ?? result.status}</span>{/if}
            </div>
            <p class="m-0 font-mono text-xs text-muted [overflow-wrap:anywhere]">{operation.resource_id}</p>
            {#if result?.error}<p class="text-xs text-danger [overflow-wrap:anywhere]" role="alert">{safeText(result.error)}</p>{/if}
          </li>
        {/each}
      </ul>
      <p class="mt-2 text-xs text-muted">Version {plan.package_version} · {owner}</p>
    </details>
  {/if}

  {#snippet operationGroups()}
  {#each inPlace ? [] : grouped.groups as group (group.kind)}
    <section aria-label={group.label} class="space-y-2">
      <h4 class="m-0 text-sm font-semibold text-foreground">{group.label} <span class="font-normal text-muted tabular-nums">({group.operations.length})</span></h4>
      <ul class="divide-y divide-separator rounded-xl border border-separator">
        {#each group.operations as operation (operation.index)}
          {@const result = resultOf(operation)}
          <li class="min-w-0 space-y-2 px-3 py-2" data-testid="plan-operation" data-action={operation.action}>
            <div class="flex flex-wrap items-center gap-2">
              <Badge class={operation.action === 'delete' || operation.action === 'trash' ? 'border-danger-border text-danger' : operation.action === 'kept' ? 'text-secondary' : 'border-info-border text-info'}>{actionLabels[operation.action] ?? operation.action}</Badge>
              <span class="min-w-0 flex-1 text-sm font-medium text-foreground [overflow-wrap:anywhere]">{operation.title}</span>
              {#if operation.risk}<Badge class="border-warning-border text-warning">{riskLabels[operation.risk] ?? operation.risk}</Badge>{/if}
              {#if result}<span class={`text-xs ${result.status === 'failed' ? 'text-danger' : 'text-muted'}`} data-testid="operation-result">{operationStatusLabels[result.status] ?? result.status}</span>{/if}
            </div>
            <p class="text-xs text-secondary [overflow-wrap:anywhere]" data-testid="operation-summary">{operation.summary}</p>
            {#if operationDetailLabel(operation.detail, operation.kind)}
              <p class="text-xs text-muted" data-testid="operation-reason">{operationDetailLabel(operation.detail, operation.kind)}</p>
            {/if}
            {#if result?.error}<p class="text-xs text-danger [overflow-wrap:anywhere]" role="alert">{safeText(result.error)}</p>{/if}
            {#if operation.diff?.length || Object.keys(operation.payload).length}
              <Button variant="link" size="inline" class="text-xs" aria-expanded={expanded[operation.index] ?? false}
                onclick={() => { expanded = { ...expanded, [operation.index]: !expanded[operation.index] }; }}>
                {expanded[operation.index] ? 'Hide technical details' : 'Show technical details'}<span class="sr-only"> for {operation.title}</span>
              </Button>
            {/if}
            {#if expanded[operation.index]}
              {#if operation.diff?.length}
                <table class="w-full text-left text-xs" aria-label={`Changes to ${operation.title}`}>
                  <thead><tr class="text-muted"><th class="pr-3 font-medium">Field</th><th class="pr-3 font-medium">From</th><th class="font-medium">To</th></tr></thead>
                  <tbody>
                    {#each operation.diff as entry (entry.path)}
                      <tr class="align-top">
                        <td class="pr-3 font-mono text-secondary [overflow-wrap:anywhere]">{entry.path}</td>
                        <td class="pr-3 font-mono text-danger [overflow-wrap:anywhere]">{formatPlanValue(entry.from)}</td>
                        <td class="font-mono text-success [overflow-wrap:anywhere]">{formatPlanValue(entry.to)}</td>
                      </tr>
                    {/each}
                  </tbody>
                </table>
              {/if}
              {#if Object.keys(operation.payload).length}
                <pre class="max-h-72 overflow-auto rounded-lg bg-inset p-2 text-xs text-secondary" aria-label={`Payload of ${operation.title}`}>{formatPlanValue(operation.payload)}</pre>
              {/if}
            {/if}
          </li>
        {/each}
      </ul>
    </section>
  {/each}
  {/snippet}

  {#if trashing}
    <p class="m-0 text-sm text-foreground" data-testid="trash-summary">{trashSummary(plan)}</p>
    <details class="space-y-3 text-sm" data-testid="trash-details">
      <summary class="cursor-pointer text-secondary">Details</summary>
      <div class="mt-2 space-y-4">{@render operationGroups()}</div>
    </details>
  {:else}
    {@render operationGroups()}
  {/if}

  {#if grouped.noopCount && !inPlace}
    <div class="text-sm text-secondary">
      <Button variant="link" size="inline" aria-expanded={showNoops} onclick={() => { showNoops = !showNoops; }}>
        {grouped.noopCount} unchanged {grouped.noopCount === 1 ? 'item' : 'items'}
      </Button>
      {#if showNoops}<ul class="mt-1 list-disc pl-5 text-xs text-muted">{#each noops as operation (operation.index)}<li>{operation.title}</li>{/each}</ul>{/if}
    </div>
  {/if}

  {#if error}<p class="text-sm text-danger" role="alert">{error}</p>{/if}

  <footer class="space-y-2 border-t border-separator pt-3">
    {#if pending}
      <div class="flex flex-wrap items-center gap-2">
        <Button onclick={apply} disabled={busy}>{busy ? 'Applying…' : updateVersion ? 'Update' : newApp ? 'Make it an app' : 'Apply'}</Button>
        <Button variant="secondary" onclick={discard} disabled={busy}>Discard</Button>
        <span class="text-xs text-muted">Expires {formatAbsoluteTime(plan.expires_at)}</span>
      </div>
    {:else if plan.status === 'stale'}
      <p class="text-sm text-secondary" role="status">Something changed since this plan was prepared, so nothing was applied. {canReplan ? 'Plan again to review the current state.' : 'Start again from the app page in the Store.'}</p>
      {#if canReplan}<Button variant="secondary" onclick={() => (onReplan && plan.status === 'stale' ? onReplan() : void replan())} disabled={busy}>Plan again</Button>
        {:else}<a class="text-sm text-accent hover:underline" href={`/store/${plan.package_id}`}>Open the app in the Store</a>{/if}
    {:else if plan.status === 'applying'}
      <p class="text-sm text-secondary" role="status">This plan is being applied.</p>
      <Button variant="secondary" size="sm" onclick={() => void refresh()} disabled={busy}>Refresh</Button>
    {:else if plan.status === 'applied'}
      <p class="text-sm text-success" role="status">Applied.</p>
    {:else if plan.status === 'failed' || plan.status === 'interrupted'}
      <p class="text-sm text-danger" role="alert">{plan.status === 'failed' ? 'Applying stopped at the first failure.' : 'Applying was interrupted.'} {canReplan ? 'Plan again to continue from the current state.' : 'Check the app before setting it up again.'}</p>
      {#if canReplan}<Button variant="secondary" onclick={() => (onReplan && plan.status === 'stale' ? onReplan() : void replan())} disabled={busy}>Plan again</Button>
      {:else}<a class="text-sm text-accent hover:underline" href={`/store/${plan.package_id}`}>Open the app in the Store</a>{/if}
    {:else}
      <p class="text-sm text-muted" role="status">This plan {endings[plan.status] ?? `is ${plan.status}`}. Nothing was applied.</p>
    {/if}
    {#if finished && configurationId && plan.action !== 'remove'}
      <a class="inline-block text-sm font-medium text-accent hover:underline" href={`/apps/${configurationId}`}>Open app page</a>
    {/if}
  </footer>
</section>
