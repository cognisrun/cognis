<script lang="ts">
  import { onMount } from 'svelte';
  import { api } from '$lib/api/client';
  import Button from '$lib/components/ui/Button.svelte';
  import { planFailure } from '$lib/packages';
  import { launcherOrder, productHref } from '$lib/store';
  import { appUpdateVersion } from '$lib/store-lifecycle';
  import { auth } from '$lib/stores/auth';
  import type { PackageConfigurationSummary } from '$lib/types/api';
  import YourAppTile from './YourAppTile.svelte';
  import './store.css';

  let apps = $state<PackageConfigurationSummary[] | null>(null);
  // Project names are decoration: without them a project app has no chip.
  let projects = $state<Record<string, string>>({});
  // Packages with a newer version waiting, from the store catalog: their tiles get an Update badge.
  let updates = $state<Set<string>>(new Set());
  let error = $state('');
  const ordered = $derived(apps ? launcherOrder(apps) : []);

  async function load(): Promise<void> {
    error = '';
    try {
      const items = await api.packages.configurations();
      apps = items;
      // The badge is a hint: without the catalog the tiles still launch.
      if (items.length && $auth.user?.role !== 'viewer') {
        void api.store.catalog()
          .then((catalog) => {
            const listings = new Map(catalog.listings.map(item => [item.package_id, item]));
            updates = new Set(items.filter(app => appUpdateVersion(listings.get(app.package_id), app)).map(app => app.id));
          })
          .catch(() => undefined);
      }
      if (items.some((item) => item.project_id)) {
        void api.projects.list()
          .then((list) => { projects = Object.fromEntries(list.map((project) => [project.project_id, project.name])); })
          .catch(() => undefined);
      }
    } catch (caught) {
      error = `Apps could not be loaded: ${planFailure(caught).message}`;
    }
  }
  onMount(() => void load());
</script>

<svelte:head><title>Apps · Cognis</title></svelte:head>
<section class="mx-auto w-full max-w-6xl space-y-6 px-4 py-6 sm:px-7 sm:py-8">
  <header class="flex flex-wrap items-center justify-between gap-3">
    <h1 class="text-2xl font-semibold tracking-tight text-strong">Apps</h1>
    <a href="/store" data-testid="open-store"
      class="store-pill strong">Store</a>
  </header>

  {#if error}
    <p class="text-sm text-danger" role="alert">{error}</p>
    <Button variant="secondary" size="sm" onclick={() => void load()}>Retry</Button>
  {:else if !apps}
    <p class="text-sm text-muted" role="status">Loading apps…</p>
  {:else if !ordered.length}
    <p class="text-sm text-muted">No apps yet. <a href="/store" class="text-accent hover:underline">Browse the Store</a> to set one up.</p>
  {:else}
    <ul class="grid grid-cols-[repeat(auto-fill,minmax(8.5rem,1fr))] gap-2 sm:gap-4" aria-label="Your apps">
      {#each ordered as item (item.id)}
        <li class="min-w-0">
          <YourAppTile app={item} updateHref={updates.has(item.id) && $auth.user?.role !== 'viewer' ? productHref(item.package_id) : null}
            project={item.project_id ? projects[item.project_id] ?? null : null} />
        </li>
      {/each}
    </ul>
  {/if}
</section>
