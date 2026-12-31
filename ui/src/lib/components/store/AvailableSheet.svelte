<script lang="ts">
  import { api } from '$lib/api/client';
  import Button from '$lib/components/ui/Button.svelte';
  import Sheet from '$lib/components/ui/Sheet.svelte';
  import { audienceKey, audienceRequest, lifecycleFailure, versionOf } from '$lib/store-lifecycle';
  import type { StoreProduct } from '$lib/types/api';

  /** Make an app available to a project the person manages, or to everyone (admins): they can then find it and get it. */
  let { open, product, onClose, onDone, onStale }: {
    open: boolean;
    product: StoreProduct;
    onClose: () => void;
    /** The audience was added; `notice` says where. */
    onDone: (notice: string) => void;
    onStale: () => void;
  } = $props();

  let chosen = $state('');
  let names = $state<Record<string, string>>({});
  // Projects are offered by name only: two choices that look the same would be a guess.
  let namesState = $state<'loading' | 'ready' | 'failed'>('loading');
  let busy = $state(false);
  let error = $state('');
  let generation = 0;

  const options = $derived(product.can_install
    .filter((audience) => audience.type === 'instance' || (audience.type === 'project' && names[audience.id ?? ''] !== undefined))
    .map((audience) => ({
      key: audienceKey(audience),
      audience,
      label: audience.type === 'instance' ? 'Everyone in this Cognis' : names[audience.id ?? ''],
    })));
  const selected = $derived(options.find((option) => option.key === chosen));

  $effect(() => {
    if (!open) return;
    const mine = ++generation;
    chosen = ''; error = ''; busy = false; namesState = 'loading';
    api.projects.list({ status: 'active' })
      .then((projects) => {
        if (mine !== generation) return;
        names = Object.fromEntries(projects.map((project) => [project.project_id, project.name]));
        namesState = 'ready';
      })
      .catch(() => { if (mine === generation) namesState = 'failed'; });
    return () => { generation += 1; };
  });

  async function make(): Promise<void> {
    if (busy || !selected) return;
    const mine = generation;
    const target = selected;
    busy = true; error = '';
    try {
      // Another instance can change an app at any time: only what this page showed is made available.
      const digest = product.remote ? versionOf(product, product.latest_version)?.release_digest : null;
      await api.store.install(product.package_id, {
        version: product.latest_version, audience: audienceRequest(target.audience), ...(digest ? { release_digest: digest } : {}),
      });
      onDone(`Made available to ${target.label}.`);
    } catch (caught) {
      const failure = lifecycleFailure(caught, 'available');
      if (mine === generation) error = failure.message;
      if (failure.refetch) onStale();
    } finally {
      if (mine === generation) busy = false;
    }
  }
</script>

<Sheet {open} {onClose} side="center" label={`Make ${product.name} available`} dismissible={!busy}>
  {#snippet header()}<h2 class="m-0 text-base font-semibold text-foreground">Make “{product.name}” available</h2>{/snippet}
  <form id="make-available-form" class="space-y-4 text-sm" onsubmit={(event) => { event.preventDefault(); void make(); }}>
    <label class="block space-y-1 text-secondary">Make available to
      <select bind:value={chosen} disabled={busy} class="min-h-11 w-full rounded-lg border border-control-border bg-surface px-3 text-foreground">
        <option value="">Choose where</option>
        {#each options as option (option.key)}<option value={option.key}>{option.label}</option>{/each}
      </select>
    </label>
    {#if namesState === 'loading'}<p class="m-0 text-muted" role="status">Loading your projects…</p>{/if}
    {#if namesState === 'failed'}<p class="m-0 text-danger" role="alert">Your projects could not be loaded. Close this and try again.</p>{/if}
    <p class="m-0 text-muted">
      {#if product.executable}
        People there will find it in the Store. Nothing runs for them until they get it themselves.
      {:else}
        People there will find it in the Store, and their agents can use what it adds.
      {/if}
    </p>
    {#if error}<p class="m-0 text-danger" role="alert">{error}</p>{/if}
  </form>
  {#snippet footer()}
    <Button variant="secondary" onclick={onClose} disabled={busy}>Cancel</Button>
    <Button type="submit" form="make-available-form" disabled={!busy && !selected} aria-busy={busy}>{busy ? 'Making available…' : 'Make available'}</Button>
  {/snippet}
</Sheet>
