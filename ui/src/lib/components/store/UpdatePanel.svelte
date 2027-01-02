<script lang="ts">
  import { onDestroy, tick } from 'svelte';
  import { api } from '$lib/api/client';
  import PlanReview from '$lib/components/packages/PlanReview.svelte';
  import { planFailure } from '$lib/packages';
  import Button from '$lib/components/ui/Button.svelte';
  import Panel from '$lib/components/ui/Panel.svelte';
  import {
    compareFromEach, compareVersions, describeChanges, lifecycleFailure, pendingUpdates, reviewedAudiences, staleUpdates, updatable, type ReleaseComparison,
  } from '$lib/store-lifecycle';
  import { setsUp } from '$lib/store';
  import type { PackagePlan, PackagePlanResult, StoreAudience, StoreProduct, StoreUpdateResult } from '$lib/types/api';
  import CapabilityList from './CapabilityList.svelte';

  /**
   * A newer release for the audiences the person manages. When it can do more than before, it needs their OK:
   * the panel shows what the server says changes for each release they start from, and an accept is bound to
   * exactly the audiences that were shown.
   */
  let { product, onChanged, onApplied }: {
    product: StoreProduct;
    onApplied?: (result: PackagePlanResult, version: string) => Promise<void>;
    /** Something changed, or what the panel showed was out of date: the page reads the product again and says `notice`. */
    onChanged: (notice: string) => void;
  } = $props();

  let busy = $state<string | null>(null);
  // The failure belongs to the panel whose button was pressed.
  let error = $state('');
  let errorKey = $state('');
  let active = true;
  onDestroy(() => { active = false; });
  let plan = $state.raw<PackagePlan | null>(null);
  let review = $state<PlanReview>();
  let choice = $state('');
  const apps = $derived(setsUp(product.kind)
    ? product.configurations.filter(app => app.can_manage && app.status !== 'removed')
    : []);
  const target = $derived(apps.length === 1 ? apps[0] : apps.find(app => app.id === choice));
  const installed = $derived(product.installed_version);

  const pending = $derived(pendingUpdates(product));
  const stale = $derived(staleUpdates(product));
  const ready = $derived(updatable(product));
  const readyComparisons = $derived(compareFromEach(product, ready));
  const readyGrew = $derived(readyComparisons.some((item) => item.grew));
  const latest = $derived(ready[0]?.update?.to_version ?? '');
  // Starting releases the person cannot see: what changed from them cannot be shown, so "the same as before" is not said.
  const hiddenStarts = $derived(readyComparisons.filter((item) => item.before === null).map((item) => item.from));

  /** What an "Accept and update" shows: the audiences that need the OK, and those already waiting for the same release. */
  const reviewedForLatest = (): StoreAudience[] => [
    ...ready.filter((item) => item.update?.needs_ok),
    ...pending.filter((group) => group.version === latest).flatMap((group) => group.audiences),
  ];

  const names = (audiences: StoreAudience[]): string => audiences.map((item) => item.label).join(', ');

  async function run(key: string, version: string, work: () => Promise<StoreUpdateResult | string | null>): Promise<void> {
    if (busy) return;
    const app = target;
    const packageId = product.package_id;
    if (apps.length && !app) {
      error = 'Choose which app to update.'; errorKey = key;
      return;
    }
    busy = key; error = ''; errorKey = '';
    try {
      const result = await work();
      if (!active) return;
      if (typeof result === 'string') return onChanged(result);
      if (!app || compareVersions(app.package_version, version) >= 0) {
        if (result) onChanged(describeChanges(product, result.changes));
        return;
      }
      if (result && !result.changes.some(change => change.version === version &&
        (change.outcome === 'updated' || change.outcome === 'accepted'))) {
        onChanged('Nothing was updated. Check the available version and try again.');
        return;
      }
      busy = 'planning';
      const next = await api.packages.createPlan({ action: 'configure', package_id: packageId, configuration_id: app.id });
      if (!active) return;
      if (next.package_id !== packageId || next.configuration_id !== app.id || next.package_version !== version ||
          next.action !== 'configure' || next.status !== 'pending') {
        error = 'The available version changed. Your app was not updated. Reload and try again.';
        return;
      }
      plan = next;
      await tick();
      if (active && !next.warnings.length) await review?.apply();
    } catch (caught) {
      if (busy === 'planning') {
        error = `Your app was not updated. ${planFailure(caught).message}`;
        return;
      }
      const failure = lifecycleFailure(caught, key.startsWith('accept') ? 'accept' : 'update');
      if (failure.refetch) onChanged(failure.message);
      else { error = failure.message; errorKey = key; }
    } finally {
      busy = null;
    }
  }

  const accept = (version: string, reviewed: StoreAudience[]): Promise<void> => run(`accept:${version}`, version, () =>
    api.store.update(product.package_id, { version, accept: true, expected: reviewedAudiences(reviewed) }));

  /**
   * Updating can only wait for an OK; when the person has just been shown what changes, pressing the button is that OK.
   * What was shown is taken at the press, before the first request: a page refresh in between never widens the OK.
   */
  function update(accepting: boolean): Promise<void> {
    const packageId = product.package_id;
    const version = latest;
    const reviewed = reviewedAudiences(reviewedForLatest());
    return run('update', version, async () => {
      const result = await api.store.update(packageId, { version });
      if (!result.changes.some((change) => change.outcome === 'pending')) return result;
      if (!accepting) return 'This update can do more than before, so it needs your OK. Look at what changes below.';
      return api.store.update(packageId, { version, accept: true, expected: reviewed });
    });
  }
</script>

{#snippet comparisonView(view: ReleaseComparison)}
  <div class="space-y-3">
    <p class="m-0 text-sm text-secondary">
      {#if view.before && view.grew}Version <span class="font-mono">{view.to}</span> can do more than <span class="font-mono">{view.from}</span>. It only takes effect after you accept.
      {:else if view.before}Version <span class="font-mono">{view.to}</span> can do the same as <span class="font-mono">{view.from}</span>.
      {:else if view.grew}Version <span class="font-mono">{view.to}</span> needs your OK. Can’t show what changed from <span class="font-mono">{view.from}</span>.
      {:else}Can’t show what changed from <span class="font-mono">{view.from}</span>.{/if}
      <span class="text-muted"> For {names(view.audiences)}.</span>
    </p>
    {#if view.runsPrograms}
      <p class="m-0 rounded-xl border border-warning-border bg-warning-subtle p-3 text-sm text-foreground" data-testid="update-runs-programs">
        This version runs its own programs on your agents’ computer. Accept it only if you trust {product.publisher.name}.
      </p>
    {/if}
    {#if view.before}
      <div class="grid gap-4 sm:grid-cols-2">
        <section aria-label={`What it can do now, from ${view.from}`} class="min-w-0 space-y-2">
          <h3 class="m-0 text-sm font-semibold text-foreground">Now</h3>
          <CapabilityList capabilities={view.before} label={`What it can do now, from ${view.from}`} />
        </section>
        <section aria-label={`What it can do after the update, from ${view.from}`} class="min-w-0 space-y-2">
          <h3 class="m-0 text-sm font-semibold text-foreground">After the update</h3>
          <CapabilityList capabilities={view.after} lines={view.lines} label={`What it can do after the update, from ${view.from}`} />
        </section>
      </div>
    {:else}
      <section aria-label={`What it can do after the update, from ${view.from}`} class="min-w-0 space-y-2">
        <h3 class="m-0 text-sm font-semibold text-foreground">After the update</h3>
        <CapabilityList capabilities={view.after} label={`What it can do after the update, from ${view.from}`} />
      </section>
    {/if}
  </div>
{/snippet}

{#if error && !errorKey}<p role="alert" class="text-sm text-danger">{error}</p>{/if}
{#if plan}
  <Panel title={`Update to ${plan.package_version}`}>
    {#key plan.plan_id}
      <PlanReview bind:this={review} {plan} updateVersion={plan.package_version}
        onApplied={(result) => { if (plan && result.status === 'applied') void onApplied?.(result, plan.package_version); }}
        onDiscarded={() => { plan = null; onChanged('Your app was not updated.'); }} />
    {/key}
  </Panel>
{:else if busy === 'planning'}
  <p role="status">Preparing your app update…</p>
{:else}
{#if apps.length > 1 && (pending.length || ready.length || (installed && apps.some(app => compareVersions(app.package_version, installed) < 0)))}
  <fieldset disabled={busy !== null}>
    <legend>Choose which app to update</legend>
    {#each apps as app (app.id)}
      <label class="flex items-center gap-2"><input type="radio" bind:group={choice} value={app.id} />{app.title} · {app.package_version}</label>
    {/each}
  </fieldset>
{/if}
{#if installed && !pending.length && !ready.length && target && compareVersions(target.package_version, installed) < 0}
  {@const version = installed}
  <Panel title="Update available">
    <Button onclick={() => void run('setup', version, async () => null)}>Update to {version}</Button>
  </Panel>
{/if}
{#each pending as group (group.version)}
  {@const views = compareFromEach(product, group.audiences)}
  <Panel title="Update needs your OK">
    <div class="space-y-4" data-testid="update-needs-ok">
      {#each views as view (view.from)}{@render comparisonView(view)}{/each}
      <Button onclick={() => void accept(group.version, group.audiences)} disabled={busy !== null && busy !== `accept:${group.version}`} aria-busy={busy === `accept:${group.version}`}>
        {busy === `accept:${group.version}` ? 'Accepting…' : apps.length ? 'Update' : 'Accept'}
      </Button>
      {#if error && errorKey === `accept:${group.version}`}<p class="m-0 text-sm text-danger" role="alert">{error}</p>{/if}
    </div>
  </Panel>
{/each}

{#if stale.length}
  <Panel title="An update is no longer available">
    <p class="m-0 text-sm text-secondary" data-testid="update-gone">
      The update that was waiting for your OK was taken back. {names(stale)} {stale.length === 1 ? 'stays' : 'stay'} on the version you have.
    </p>
  </Panel>
{/if}

{#if ready.length && readyComparisons.length}
  {#if readyGrew}
    <Panel title="Update needs your OK">
      <div class="space-y-4" data-testid="update-needs-ok">
        {#each readyComparisons as view (view.from)}{@render comparisonView(view)}{/each}
        <Button onclick={() => void update(true)} disabled={busy !== null && busy !== 'update'} aria-busy={busy === 'update'}>
          {busy === 'update' ? 'Accepting…' : apps.length ? 'Update' : 'Accept and update'}
        </Button>
        {#if error && errorKey === 'update'}<p class="m-0 text-sm text-danger" role="alert">{error}</p>{/if}
      </div>
    </Panel>
  {:else}
    <Panel title="Update available">
      <div class="space-y-3" data-testid="update-available">
        <p class="m-0 text-sm text-secondary">
          Version <span class="font-mono">{latest}</span> is ready.
          {#if hiddenStarts.length}Can’t show what changed from <span class="font-mono">{hiddenStarts.join(', ')}</span>.{:else}It can do the same as before.{/if}
        </p>
        <p class="m-0 text-sm text-muted">This updates: {names(ready)}.</p>
        <Button onclick={() => void update(false)} disabled={busy !== null && busy !== 'update'} aria-busy={busy === 'update'}>
          {busy === 'update' ? 'Updating…' : `Update to ${latest}`}
        </Button>
        {#if error && errorKey === 'update'}<p class="m-0 text-sm text-danger" role="alert">{error}</p>{/if}
      </div>
    </Panel>
  {/if}
{/if}
{/if}
