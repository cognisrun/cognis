<script lang="ts">
  /**
   * Choose which models fill the grades (cognis/fast|standard|smart|frontier).
   * `global` fills the instance's grades from the shared providers (administrators).
   * `user` lets a person use the instance's models (writes nothing) or add their own
   * subscription, which fills only their own grades from their own providers.
   * Onboarding and Settings → Routing embed it; it calls the model-plans API only.
   */
  import { onMount } from 'svelte';
  import Check from 'lucide-svelte/icons/check';
  import { api, asApiError } from '$lib/api/client';
  import { GRADE_LABELS, identityLabel } from '$lib/model-grades';
  import { PRESET_LABELS, type ProviderPreset } from '$lib/providers';
  import Button from '$lib/components/ui/Button.svelte';
  import Badge from '$lib/components/ui/Badge.svelte';
  import type { ModelPlansResponse, ModelReconcileResponse } from '$lib/types/api';

  let {
    scope = 'global',
    applyLabel = 'Use this plan',
    ownOnly = false,
    onapplied
  }: {
    scope?: 'global' | 'user';
    applyLabel?: string;
    /** The caller already asked whose models to use: a person's picker offers only their own plans. */
    ownOnly?: boolean;
    /** `null` when the person keeps the instance's models and nothing was written. */
    onapplied?: (result: ModelReconcileResponse | null) => void | Promise<void>;
  } = $props();

  let data = $state<ModelPlansResponse | null>(null);
  let source = $state<'instance' | 'own'>('instance');
  let selected = $state<string | null>(null);
  let busy = $state(false);
  let error = $state('');
  const own = $derived(scope === 'user');
  const hasInstanceGrades = $derived((data?.system_grades.length ?? 0) > 0);
  const choosingPlan = $derived(!own || source === 'own');
  const plans = $derived(own ? data?.personal_plans ?? [] : data?.plans ?? []);
  const recommended = $derived(own ? data?.personal_recommended : data?.recommended);
  const current = $derived(
    (own ? data?.personal_current : data?.current)?.find((grade) => grade.plan)?.plan ?? null
  );

  async function load() {
    data = await api.modelPlans.list();
    if (own && (ownOnly || !hasInstanceGrades || data.personal_current.length)) source = 'own';
    const available = plans.filter((plan) => plan.available).map((plan) => plan.plan_id);
    selected = [current, recommended].find((id) => id && available.includes(id)) ?? available[0] ?? null;
  }

  async function apply() {
    if (!choosingPlan) {
      await onapplied?.(null);
      return;
    }
    if (!selected) return;
    busy = true; error = '';
    try {
      const result = await api.modelPlans.apply(own ? { plan_id: selected, scope: 'user' } : { plan_id: selected });
      await load();
      await onapplied?.(result);
    } catch (caught) { error = asApiError(caught).message; }
    finally { busy = false; }
  }

  function missingProvider(presets: string[]): string {
    if (!presets.length) return 'Add a provider first.';
    const names = presets.map((preset) => PRESET_LABELS[preset as ProviderPreset] ?? preset).join(' or ');
    return own ? `Add your own ${names} first.` : `Add ${names} first.`;
  }

  onMount(() => { void load().catch((caught) => { error = asApiError(caught).message; }); });
</script>

<div class="space-y-3">
  {#if !data}
    <p class="text-sm text-muted" role="status">{error || 'Loading plans…'}</p>
  {:else}
    {#if own && !ownOnly}
      <div class="grid gap-3 sm:grid-cols-2" role="radiogroup" aria-label="Whose models">
        <Button variant="ghost" size="inline" role="radio" aria-checked={source === 'instance'} disabled={busy || !hasInstanceGrades}
          class="block h-auto w-full rounded-xl border p-4 text-left text-foreground {source === 'instance' ? 'border-accent bg-accent-subtle' : 'border-control-border hover:border-border-strong'}"
          onclick={() => { source = 'instance'; }}>
          <strong class="text-strong">Use this instance's models</strong>
          <p class="mt-1 text-xs leading-5 text-muted">
            {hasInstanceGrades ? 'Nothing to set up; your agents use what this instance offers.' : 'This instance has no models of its own yet.'}
          </p>
        </Button>
        <Button variant="ghost" size="inline" role="radio" aria-checked={source === 'own'} disabled={busy}
          class="block h-auto w-full rounded-xl border p-4 text-left text-foreground {source === 'own' ? 'border-accent bg-accent-subtle' : 'border-control-border hover:border-border-strong'}"
          onclick={() => { source = 'own'; }}>
          <strong class="text-strong">Add my own subscription</strong>
          <p class="mt-1 text-xs leading-5 text-muted">Your agents use your own provider. Nobody else uses it.</p>
        </Button>
      </div>
    {/if}
    {#if choosingPlan}
      <div class="grid gap-3 sm:grid-cols-2" role="radiogroup" aria-label="Model plan">
        {#each plans as plan (plan.plan_id)}
          <Button variant="ghost" size="inline" role="radio" aria-checked={selected === plan.plan_id} disabled={busy || !plan.available}
            class="block h-auto w-full rounded-xl border p-4 text-left text-foreground {selected === plan.plan_id ? 'border-accent bg-accent-subtle' : 'border-control-border hover:border-border-strong'}"
            onclick={() => { selected = plan.plan_id; }}>
            <div class="flex items-center gap-2">
              <strong class="text-strong">{plan.label}</strong>
              {#if plan.plan_id === current}<Badge>Current</Badge>
              {:else if plan.plan_id === recommended}<Badge>Recommended</Badge>{/if}
              {#if selected === plan.plan_id}<Check class="ml-auto h-4 w-4 text-accent" aria-hidden="true" />{/if}
            </div>
            <p class="mt-1 text-xs leading-5 text-muted">{plan.description}</p>
            {#if plan.available}
              <dl class="mt-3 grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs">
                {#each plan.grades as grade (grade.grade)}
                  <dt class="text-muted">{GRADE_LABELS[grade.grade]}</dt>
                  <dd class="truncate text-foreground">{identityLabel(grade.identity)}</dd>
                {/each}
              </dl>
            {:else}
              <p class="mt-3 text-xs text-muted">{missingProvider(plan.presets)}</p>
            {/if}
          </Button>
        {/each}
      </div>
    {/if}
    {#if error}<p role="alert" class="text-sm text-danger">{error}</p>{/if}
    <Button onclick={apply} disabled={busy || (choosingPlan && !selected)}>{busy ? 'Applying…' : applyLabel}</Button>
  {/if}
</div>
