<script lang="ts">
  /**
   * Settings → Routing: the grades the person's agents use (their own, else the
   * instance's), the plans that fill them, and model offers.
   */
  import { onMount } from 'svelte';
  import { api, asApiError } from '$lib/api/client';
  import { GRADE_LABELS, GRADE_USES, identityLabel } from '$lib/model-grades';
  import Button from '$lib/components/ui/Button.svelte';
  import Badge from '$lib/components/ui/Badge.svelte';
  import Card from '$lib/components/ui/Card.svelte';
  import ModelPlanPicker from './ModelPlanPicker.svelte';
  import type { ModelGradeView, ModelOfferView } from '$lib/types/api';

  let { canManage = false, onchange }: { canManage?: boolean; onchange?: () => void | Promise<void> } = $props();

  let grades = $state<ModelGradeView[]>([]);
  let offers = $state<ModelOfferView[]>([]);
  let loaded = $state(false);
  let busy = $state(false);
  let error = $state('');
  /** Which grades the open plan picker fills: the person's own or the instance's. */
  let choosing = $state<'user' | 'global' | null>(null);

  function toggle(scope: 'user' | 'global') {
    choosing = choosing === scope ? null : scope;
  }

  async function load() {
    const [gradeList, offerList] = await Promise.all([
      api.modelPlans.grades(),
      api.modelPlans.offers(null)
    ]);
    grades = gradeList.grades;
    offers = offerList.offers.filter((offer) => offer.status === 'open' || offer.status === 'unresolved');
    loaded = true;
  }

  async function run(action: () => Promise<unknown>) {
    busy = true; error = '';
    try { await action(); await load(); await onchange?.(); }
    catch (caught) { error = asApiError(caught).message; }
    finally { busy = false; }
  }

  onMount(() => { void load().catch((caught) => { error = asApiError(caught).message; loaded = true; }); });
</script>

<Card class="p-5">
  <div class="flex items-start justify-between gap-3">
    <div>
      <h2 id="model-grades" class="text-lg font-semibold text-strong">Model grades</h2>
      <p class="mt-1 text-sm text-muted">Agents and features ask for a grade. Automatic grades follow your providers and move to new versions.</p>
    </div>
    <div class="flex shrink-0 flex-wrap justify-end gap-2">
      <Button variant="secondary" size="sm" disabled={busy} onclick={() => toggle('user')}>{choosing === 'user' ? 'Close' : 'Choose my models'}</Button>
      {#if canManage}
        <Button variant="secondary" size="sm" disabled={busy} onclick={() => toggle('global')}>{choosing === 'global' ? 'Close' : 'Change instance plan'}</Button>
      {/if}
    </div>
  </div>

  {#if choosing}
    <div class="mt-4 border-t border-separator pt-4">
      {#key choosing}
        <ModelPlanPicker scope={choosing} onapplied={async () => { choosing = null; await load(); await onchange?.(); }} />
      {/key}
    </div>
  {/if}

  {#if !loaded}
    <p class="mt-4 text-sm text-muted" role="status">Loading grades…</p>
  {:else}
    <ul class="mt-4 divide-y divide-separator rounded-xl border border-separator" aria-label="Model grades">
      {#each grades as grade (grade.grade)}
        <li class="px-4 py-3">
          <div class="flex items-center gap-2">
            <span class="shrink-0 font-medium text-strong">{GRADE_LABELS[grade.grade]}</span>
            <code class="hidden shrink-0 text-xs text-muted sm:inline">cognis/{grade.grade}</code>
            <span class="ml-auto min-w-0 truncate text-sm text-foreground">{identityLabel(grade.identity)}</span>
            {#if grade.owner_scope === 'user'}<Badge class="shrink-0">Yours</Badge>{/if}
            {#if grade.mode}<Badge class="shrink-0">{grade.mode === 'auto' ? 'Auto' : 'Pinned'}</Badge>{/if}
          </div>
          <div class="mt-0.5 flex flex-wrap items-center gap-x-3 text-xs text-muted">
            <span class="min-w-0 flex-1">{GRADE_USES[grade.grade]}</span>
            {#if grade.targets.length}
              <span class="truncate">{grade.targets.map((target) => target.provider_id).join(' → ')}</span>
            {/if}
            {#if grade.mode === 'pinned' && (grade.owner_scope === 'user' || canManage)}
              <Button variant="link" size="inline" class="text-xs" disabled={busy} onclick={() => run(() => api.modelPlans.setGradeMode(grade.grade, 'auto', undefined, grade.owner_scope))}>Use automatic</Button>
            {/if}
          </div>
        </li>
      {/each}
    </ul>
    {#if offers.length}
      <h3 class="mt-5 text-sm font-semibold text-strong">Model updates</h3>
      <ul class="mt-2 divide-y divide-separator rounded-xl border border-separator" aria-label="Model updates">
        {#each offers as offer (offer.offer_id)}
          <li class="flex flex-wrap items-center gap-3 px-4 py-3 text-sm">
            <div class="min-w-0 flex-1">
              <p class="text-foreground">{offer.subject_label}</p>
              <p class="text-xs text-muted">
                {#if offer.status === 'unresolved'}{offer.from_model} is no longer offered. Choose another model.
                {:else}{offer.from_model} → {offer.to_model}{/if}
              </p>
            </div>
            {#if offer.status === 'open'}
              <Button variant="secondary" size="sm" disabled={busy} onclick={() => run(() => api.modelPlans.acceptOffer(offer.offer_id))}>Update</Button>
              <Button variant="ghost" size="sm" disabled={busy} onclick={() => run(() => api.modelPlans.dismissOffer(offer.offer_id))}>Keep current</Button>
            {/if}
          </li>
        {/each}
      </ul>
    {/if}
  {/if}
  {#if error}<p role="alert" class="mt-3 text-sm text-danger">{error}</p>{/if}
</Card>
