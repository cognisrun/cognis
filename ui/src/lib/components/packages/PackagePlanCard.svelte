<script lang="ts">
  import { api } from '$lib/api/client';
  import Button from '$lib/components/ui/Button.svelte';
  import { planFailure } from '$lib/packages';
  import type { PackagePlan } from '$lib/types/api';
  import PlanReview from './PlanReview.svelte';

  /** Chat card for a `package_plan` tool result: the current plan state, fetched by ID. */
  let { planId }: { planId: string } = $props();

  let plan = $state<PackagePlan | null>(null);
  let error = $state('');
  let attempt = $state(0);

  $effect(() => {
    void attempt;
    const id = planId;
    let cancelled = false;
    plan = null; error = '';
    api.packages.plan(id)
      .then((loaded) => { if (!cancelled) plan = loaded; })
      .catch((caught) => { if (!cancelled) error = `The plan could not be loaded: ${planFailure(caught).message}`; });
    return () => { cancelled = true; };
  });
</script>

<div class="min-w-0 rounded-xl border border-separator p-3" data-testid="package-plan-card">
  {#if plan}
    {#key plan.plan_id}<PlanReview {plan} />{/key}
  {:else if error}
    <p class="text-sm text-danger" role="alert">{error}</p>
    <Button variant="secondary" size="sm" class="mt-2" onclick={() => { attempt += 1; }}>Retry</Button>
  {:else}
    <p class="text-sm text-muted" role="status">Loading plan…</p>
  {/if}
</div>
