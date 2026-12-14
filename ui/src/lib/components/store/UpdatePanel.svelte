<script lang="ts">
  import { api } from '$lib/api/client';
  import Button from '$lib/components/ui/Button.svelte';
  import Panel from '$lib/components/ui/Panel.svelte';
  import {
    compareFromEach, describeChanges, lifecycleFailure, pendingUpdates, reviewedAudiences, staleUpdates, updatable, type ReleaseComparison,
  } from '$lib/store-lifecycle';
  import type { StoreAudience, StoreProduct } from '$lib/types/api';
  import CapabilityList from './CapabilityList.svelte';

  /**
   * A newer release for the audiences the person manages. When it can do more than before, it needs their OK:
   * the panel shows what the server says changes for each release they start from, and an accept is bound to
   * exactly the audiences that were shown.
   */
  let { product, onChanged }: {
    product: StoreProduct;
    /** Something changed, or what the panel showed was out of date: the page reads the product again and says `notice`. */
    onChanged: (notice: string) => void;
  } = $props();

  let busy = $state<string | null>(null);
  // The failure belongs to the panel whose button was pressed.
  let error = $state('');
  let errorKey = $state('');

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

  async function run(key: string, work: () => Promise<string>): Promise<void> {
    if (busy) return;
    busy = key; error = ''; errorKey = '';
    try {
      onChanged(await work());
    } catch (caught) {
      const failure = lifecycleFailure(caught, key.startsWith('accept') ? 'accept' : 'update');
      if (failure.refetch) onChanged(failure.message);
      else { error = failure.message; errorKey = key; }
    } finally {
      busy = null;
    }
  }

  const accept = (version: string, reviewed: StoreAudience[]): Promise<void> => run(`accept:${version}`, async () => {
    const result = await api.store.update(product.package_id, { version, accept: true, expected: reviewedAudiences(reviewed) });
    return describeChanges(product, result.changes);
  });

  /**
   * Updating can only wait for an OK; when the person has just been shown what changes, pressing the button is that OK.
   * What was shown is taken at the press, before the first request: a page refresh in between never widens the OK.
   */
  function update(accepting: boolean): Promise<void> {
    const packageId = product.package_id;
    const version = latest;
    const reviewed = reviewedAudiences(reviewedForLatest());
    return run('update', async () => {
      const result = await api.store.update(packageId, { version });
      if (!result.changes.some((change) => change.outcome === 'pending')) return describeChanges(product, result.changes);
      if (!accepting) return 'This update can do more than before, so it needs your OK. Look at what changes below.';
      const accepted = await api.store.update(packageId, { version, accept: true, expected: reviewed });
      return describeChanges(product, accepted.changes);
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

{#each pending as group (group.version)}
  {@const views = compareFromEach(product, group.audiences)}
  <Panel title="Update needs your OK">
    <div class="space-y-4" data-testid="update-needs-ok">
      {#each views as view (view.from)}{@render comparisonView(view)}{/each}
      <Button onclick={() => void accept(group.version, group.audiences)} disabled={busy !== null && busy !== `accept:${group.version}`} aria-busy={busy === `accept:${group.version}`}>
        {busy === `accept:${group.version}` ? 'Accepting…' : 'Accept'}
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
          {busy === 'update' ? 'Accepting…' : 'Accept and update'}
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
