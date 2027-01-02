<script lang="ts">
  import { onMount, tick, untrack } from 'svelte';
  import { api } from '$lib/api/client';
  import HealthDot from '$lib/components/packages/HealthDot.svelte';
  import AppIcon from '$lib/components/packages/AppIcon.svelte';
  import Badge from '$lib/components/ui/Badge.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import Card from '$lib/components/ui/Card.svelte';
  import Input from '$lib/components/ui/Input.svelte';
  import Panel from '$lib/components/ui/Panel.svelte';
  import SegmentedControl from '$lib/components/ui/SegmentedControl.svelte';
  import Sheet from '$lib/components/ui/Sheet.svelte';
  import { planFailure } from '$lib/packages';
  import {
    categoryLabel, comesWithCognis, comesWithText, discoverRows, heroListings, instanceListings, integrationListings, launcherOrder, listingAction, productHref,
    searchListings, silentInstances, sourceLabels,
  } from '$lib/store';
  import { appUpdateVersion, lifecycleFailure } from '$lib/store-lifecycle';
  import { packageHealthPresentation } from '$lib/status';
  import { auth } from '$lib/stores/auth';
  import type { PackageConfigurationSummary, Project, StoreCatalog, StoreListing } from '$lib/types/api';
  import ListingCard from './ListingCard.svelte';
  import StoreHero from './StoreHero.svelte';
  import YourAppTile from './YourAppTile.svelte';
  import './store.css';

  // `categories` is part of Discover: its chips open it, and the control shows Discover while it is open.
  type Tab = 'discover' | 'categories' | 'installed';
  const sections: { value: 'discover' | 'installed'; label: string }[] = [
    { value: 'discover', label: 'Discover' }, { value: 'installed', label: 'Yours' },
  ];
  /** The Your apps row shows this many; Manage leads to all of them. */
  const YOUR_APPS_SHOWN = 8;

  let { tab = 'discover', category = null, projectId = null, onSelect }: {
    tab?: Tab; category?: string | null;
    /** A setup started from this project: every app opened from here is set up in it. */
    projectId?: string | null;
    onSelect: (tab: Tab, category?: string | null) => void;
  } = $props();

  let catalog = $state<StoreCatalog | null>(null);
  // The person's own apps, for the Your apps row and the cards' Open; the row is left out when they cannot be read.
  let apps = $state<PackageConfigurationSummary[]>([]);
  let error = $state('');
  let query = $state('');
  let project = $state<Project | null>(null);
  let projectError = $state('');
  // Removing an app the person got: ask first, say what happened.
  let removing = $state<StoreListing | null>(null);
  let removeBusy = $state(false);
  let removeError = $state('');
  let notice = $state('');

  async function remove(): Promise<void> {
    if (removeBusy || !removing) return;
    const listing = removing;
    removeBusy = true; removeError = '';
    try {
      await api.store.remove(listing.package_id, { audience: { type: 'user' } });
      removing = null;
      notice = `${listing.name} is removed for you.`;
      await load();
    } catch (caught) {
      const failure = lifecycleFailure(caught, 'remove');
      removeError = failure.message;
      if (failure.refetch) void load();
    } finally {
      removeBusy = false;
    }
  }

  async function load(): Promise<void> {
    error = '';
    try { catalog = await api.store.catalog(); }
    catch (caught) { error = `The store could not be loaded: ${planFailure(caught).message}`; }
  }
  // Other instances are asked in the background. Look again for their answers, longer than one may take, but not for ever.
  let looks = 0;
  $effect(() => {
    if (!catalog?.instances.some((item) => item.asking) || looks >= 10) return;
    looks += 1;
    const timer = setTimeout(() => {
      // What is shown stays when this fails: nobody asked for it. The next look may work.
      api.store.catalog().then((value) => { catalog = value; }).catch(() => { if (catalog) catalog = { ...catalog }; });
    }, 3000);
    return () => clearTimeout(timer);
  });
  async function loadApps(): Promise<void> {
    apps = await api.packages.configurations().catch(() => []);
  }

  onMount(() => {
    void load();
    if (!projectId) void loadApps();
    if (projectId) {
      api.projects.detail(projectId).then((found) => { project = found; })
        .catch(() => { projectError = 'This project is no longer available to you.'; });
    }
  });

  // Opening or leaving a category replaces the control that had focus: move focus to the panel.
  let panel = $state<HTMLDivElement | null>(null);
  let shownCategory = untrack(() => category);
  $effect(() => {
    if (category === shownCategory) return;
    shownCategory = category;
    void tick().then(() => panel?.focus());
  });

  const searching = $derived(query.trim().length > 0);
  const results = $derived(catalog ? searchListings(catalog.listings, catalog.categories, query) : []);
  const rows = $derived(catalog ? discoverRows(catalog) : []);
  const installed = $derived(catalog?.listings.filter((item) => item.installed_version !== null) ?? []);
  const viewer = $derived($auth.user?.role === 'viewer');
  const actionOf = (listing: StoreListing) => listingAction(listing, { configurations: apps, projectId, viewer });
  const heroes = $derived(catalog ? heroListings(catalog) : []);
  const bundled = $derived(catalog ? comesWithCognis(catalog) : []);
  const integrations = $derived(catalog ? integrationListings(catalog) : []);
  const remote = $derived(catalog ? instanceListings(catalog) : []);
  const silent = $derived(catalog ? silentInstances(catalog) : null);
  const yourApps = $derived(launcherOrder(apps));
  const listingsById = $derived(new Map(catalog?.listings.map(item => [item.package_id, item])));
  const setupUpdates = $derived(new Set(apps
    .filter(app => appUpdateVersion(listingsById.get(app.package_id), app))
    .map(app => app.package_id)));
  const counts = $derived(catalog ? Object.fromEntries(catalog.categories.map((item) => [item.id, catalog!.listings.filter((listing) => listing.category === item.id).length])) : {});
  const inCategory = $derived(catalog && category ? catalog.listings.filter((item) => item.category === category) : []);
</script>

<svelte:head><title>Store · Cognis</title></svelte:head>
<section class="store-view mx-auto w-full max-w-6xl space-y-6 px-4 py-6 sm:px-7 sm:py-8">
  <header class="flex flex-wrap items-center gap-x-4 gap-y-3">
    <h1 class="m-0 text-3xl font-semibold tracking-tight text-strong">Store</h1>
    {#if catalog}
      <div class="ml-auto sm:ml-0">
        <SegmentedControl options={sections} value={tab === 'installed' ? 'installed' : 'discover'} label="Store sections"
          onchange={(next) => { query = ''; onSelect(next, null); }} />
      </div>
    {/if}
    <div class="w-full sm:ml-auto sm:w-80">
      <Input type="search" bind:value={query} placeholder="Search apps and skills" aria-label="Search the store" disabled={!catalog} />
    </div>
  </header>

  {#if projectId}
    <p class="text-sm text-secondary" data-testid="store-project" role="status">
      {#if projectError}{projectError}{:else}Setting up an app in <span class="font-medium text-foreground">{project?.name ?? 'the project'}</span>.{/if}
      <a href={`/projects/${encodeURIComponent(projectId)}?tab=apps`} class="ml-1 text-accent hover:underline">Back to the project</a>
    </p>
  {/if}

  {#if error}
    <p class="text-sm text-danger" role="alert">{error}</p>
    <Button variant="secondary" size="sm" onclick={() => void load()}>Retry</Button>
  {:else if !catalog}
    <p class="text-sm text-muted" role="status">Loading the store…</p>
  {:else}
    {#if catalog.store_status === 'unreachable'}
      <p class="m-0 text-sm text-muted" role="status" data-testid="store-unreachable">Cognis Store isn't reachable right now</p>
    {/if}

    <div bind:this={panel} tabindex="-1" class="min-w-0 space-y-8 outline-none" data-testid={`store-panel-${tab}`}>
      {#if searching}
        <h2 class="text-sm font-semibold text-foreground" aria-live="polite">{results.length} {results.length === 1 ? 'result' : 'results'} for “{query.trim()}”</h2>
        {#if results.length}
          <ul class="store-card-row" aria-label="Search results">
            {#each results as listing (listing.package_id)}<li class="min-w-0"><ListingCard {listing} categories={catalog.categories} {projectId} action={actionOf(listing)} /></li>{/each}
          </ul>
        {:else}
          <p class="text-sm text-muted">Nothing matches. Try another word, or browse the categories.</p>
        {/if}
      {:else if tab === 'discover'}
        {#if yourApps.length}
          <section aria-labelledby="store-your-apps" data-testid="store-your-apps">
            <div class="mb-3 flex items-baseline justify-between gap-3">
              <h2 id="store-your-apps" class="m-0 text-lg font-semibold text-foreground">Your apps</h2>
              <a href="/apps" class="text-sm font-medium text-accent hover:underline">Manage</a>
            </div>
            <ul class="-mx-1 flex gap-2 overflow-x-auto px-1 pb-1 pt-2 [scrollbar-width:none] sm:gap-4" aria-label="Your apps">
              {#each yourApps.slice(0, YOUR_APPS_SHOWN) as app (app.id)}
                <li class="w-[5.25rem] shrink-0 sm:w-24">
                  <YourAppTile {app} compact updateHref={appUpdateVersion(listingsById.get(app.package_id), app) && !viewer ? productHref(app.package_id) : null} />
                </li>
              {/each}
            </ul>
          </section>
        {/if}

        {#if heroes.length}
          <StoreHero slides={heroes} {projectId} {actionOf} />
        {/if}

        {#if integrations.length}
          <section aria-labelledby="store-integrations" data-testid="store-integrations">
            <h2 id="store-integrations" class="mb-1 text-lg font-semibold text-foreground">Integrations</h2>
            <p class="m-0 mb-3 text-sm text-muted">Connect your accounts once. Your agents and apps then use them.</p>
            <ul class="grid gap-x-6 gap-y-1 sm:grid-cols-2 lg:grid-cols-3" aria-label="Integrations">
              {#each integrations as listing (listing.package_id)}
                {@const action = actionOf(listing)}
                {@const connected = apps.some((app) => app.package_id === listing.package_id && app.status !== 'removed')}
                <li class="flex min-w-0 items-center gap-3 border-b border-separator py-2.5" data-testid="integration-item">
                  <AppIcon src={listing.icon_url} class="store-icon h-11 w-11" />
                  <a href={productHref(listing.package_id, projectId)} class="min-w-0 flex-1 rounded-md focus-visible:outline focus-visible:outline-accent">
                    <span class="block truncate text-sm font-semibold text-foreground">{listing.name}</span>
                    <span class="block truncate text-xs text-muted">{connected ? 'Connected' : listing.tagline}</span>
                  </a>
                  {#if action?.href}<a href={action.href} class="store-pill shrink-0" aria-label={`${connected ? action.label : 'Connect'} ${listing.name}`}>{connected ? action.label : 'Connect'}</a>{/if}
                </li>
              {/each}
            </ul>
          </section>
        {/if}

        {#each rows as row (row.id)}
          <section aria-labelledby={`store-row-${row.id}`} data-testid="store-row">
            <h2 id={`store-row-${row.id}`} class="mb-3 text-lg font-semibold text-foreground">{row.title}</h2>
            <ul class="store-card-row">
              {#each row.listings as listing (listing.package_id)}
                <li class="min-w-0"><ListingCard {listing} categories={catalog.categories} {projectId} action={actionOf(listing)} /></li>
              {/each}
            </ul>
          </section>
        {:else}
          {#if !bundled.length && !remote.length}<p class="text-sm text-muted">The store has no apps yet.</p>{/if}
        {/each}

        {#if remote.length || silent}
          <section aria-labelledby="store-instances" data-testid="store-instances">
            <h2 id="store-instances" class="mb-1 text-lg font-semibold text-foreground">From other Cognis instances</h2>
            <p class="m-0 mb-3 text-sm text-muted">
              Made by people there. Cognis Store has not reviewed them.
              {#if silent}<span role="status" data-testid="store-instances-silent">{silent}{#if remote.length}{' '}You see what was offered before.{/if}</span>{/if}
            </p>
            {#if remote.length}
              <ul class="store-card-row" aria-label="From other Cognis instances">
                {#each remote as listing (listing.package_id)}
                  <li class="min-w-0"><ListingCard {listing} categories={catalog.categories} {projectId} action={actionOf(listing)} /></li>
                {/each}
              </ul>
            {/if}
          </section>
        {/if}

        {#if catalog.categories.some((item) => counts[item.id])}
          <section aria-labelledby="store-categories">
            <h2 id="store-categories" class="mb-3 text-lg font-semibold text-foreground">Categories</h2>
            <ul class="flex flex-wrap gap-2" aria-label="Categories">
              {#each catalog.categories.filter((item) => counts[item.id]) as item (item.id)}
                <li>
                  <a href={`/store?tab=categories&category=${encodeURIComponent(item.id)}`} class="store-pill gap-2"
                    onclick={(event) => { event.preventDefault(); onSelect('categories', item.id); }}>
                    {item.label}<span class="text-xs font-medium tabular-nums opacity-70">{counts[item.id]}</span>
                  </a>
                </li>
              {/each}
            </ul>
          </section>
        {/if}

        {#if bundled.length}
          <section aria-labelledby="store-comes-with" data-testid="store-comes-with-cognis">
            <h2 id="store-comes-with" class="mb-1 text-lg font-semibold text-foreground">Comes with Cognis</h2>
            <p class="m-0 mb-3 text-sm text-muted">Already part of your Cognis. Set them up when you want them.</p>
            <ul class="grid gap-x-6 gap-y-1 sm:grid-cols-2 lg:grid-cols-3" aria-label="Comes with Cognis">
              {#each bundled as listing (listing.package_id)}
                {@const action = actionOf(listing)}
                <li class="flex min-w-0 items-center gap-3 border-b border-separator py-2.5" data-testid="comes-with-cognis-item">
                  <AppIcon src={listing.icon_url} class="store-icon h-11 w-11" />
                  <a href={productHref(listing.package_id, projectId)} class="min-w-0 flex-1 rounded-md focus-visible:outline focus-visible:outline-accent">
                    <span class="block truncate text-sm font-semibold text-foreground">{listing.name}</span>
                    <span class="block truncate text-xs text-muted">{listing.tagline}</span>
                  </a>
                  {#if action?.href}<a href={action.href} class="store-pill shrink-0" aria-label={`${action.label} ${listing.name}`}>{action.label}</a>{/if}
                </li>
              {/each}
            </ul>
          </section>
        {/if}
      {:else if tab === 'categories'}
        <div class="flex flex-wrap items-baseline gap-x-3 gap-y-1">
          <Button variant="link" size="inline" class="text-sm" onclick={() => onSelect(category ? 'categories' : 'discover', null)}>{category ? 'All categories' : 'Discover'}</Button>
          <h2 class="m-0 text-lg font-semibold text-foreground">{category ? categoryLabel(catalog.categories, category) : 'Categories'}</h2>
        </div>
        {#if category}
          {#if inCategory.length}
            <ul class="store-card-row" aria-label={categoryLabel(catalog.categories, category)}>
              {#each inCategory as listing (listing.package_id)}<li class="min-w-0"><ListingCard {listing} categories={catalog.categories} {projectId} action={actionOf(listing)} /></li>{/each}
            </ul>
          {:else}
            <p class="text-sm text-muted">Nothing in this category yet.</p>
          {/if}
        {:else}
          <ul class="grid gap-3 sm:grid-cols-2 lg:grid-cols-4" aria-label="Categories">
            {#each catalog.categories.filter((item) => counts[item.id]) as item (item.id)}
              <li>
                <Card class="p-4">
                  <a href={`/store?tab=categories&category=${encodeURIComponent(item.id)}`} class="flex items-baseline justify-between gap-2 rounded-2xl focus-visible:outline focus-visible:outline-accent"
                    onclick={(event) => { event.preventDefault(); onSelect('categories', item.id); }}>
                    <span class="text-base font-semibold text-foreground">{item.label}</span>
                    <span class="text-xs tabular-nums text-muted">{counts[item.id]}</span>
                  </a>
                </Card>
              </li>
            {/each}
          </ul>
        {/if}
      {:else}
        <Panel title="Installed">
          {#if installed.length}
            <ul class="divide-y divide-separator" aria-label="Installed">
              {#each installed as listing (listing.package_id)}
                {@const health = packageHealthPresentation(listing.health_status)}
                <li class="flex min-w-0 flex-wrap items-center gap-x-4 gap-y-2 py-3" data-testid="installed-row">
                  <AppIcon src={listing.icon_url} class="h-10 w-10" />
                  <a href={productHref(listing.package_id, projectId)} class="min-w-0 flex-1 focus-visible:outline focus-visible:outline-accent">
                    <span class="block truncate text-sm font-medium text-foreground">{listing.name}</span>
                    <span class="block truncate font-mono text-xs text-muted">{listing.installed_version}</span>
                  </a>
                  <Badge>{sourceLabels[listing.source]}</Badge>
                  {#if listing.configuration_count}
                    <span class="inline-flex items-center gap-1.5 text-xs text-secondary">
                      <HealthDot status={listing.health_status} />
                      {listing.configuration_count} {listing.configuration_count === 1 ? 'app' : 'apps'} · {health.label}
                    </span>
                  {:else}
                    <span class="text-xs text-muted">Not set up</span>
                  {/if}
                  {#if !viewer && (listing.update_available || setupUpdates.has(listing.package_id))}<a href={productHref(listing.package_id, projectId)} class="text-sm font-medium text-accent hover:underline">Update to {listing.update_available ? listing.latest_version : listing.installed_version}</a>
                  {:else if comesWithText(listing)}<span class="text-xs text-muted" data-testid="comes-with">{comesWithText(listing)}</span>{/if}
                  {#if listing.source !== 'bundled' && $auth.user?.role !== 'viewer'}
                    <Button variant="ghost" size="sm" aria-label={`Remove ${listing.name}`} onclick={() => { notice = ''; removeError = ''; removing = listing; }}>Remove</Button>
                  {/if}
                </li>
              {/each}
            </ul>
          {:else}
            <p class="text-sm text-muted">Nothing is installed yet.</p>
          {/if}
          {#if notice}<p class="mt-3 text-sm text-secondary" role="status" data-testid="store-notice">{notice}</p>{/if}
        </Panel>
      {/if}
    </div>

    <Sheet open={removing !== null} onClose={() => { if (!removeBusy) removing = null; }} side="center" label="Remove the app" dismissible={!removeBusy}>
      {#snippet header()}<h2 class="m-0 text-base font-semibold text-foreground">Remove {removing?.name} for you?</h2>{/snippet}
      <div class="space-y-3 text-sm">
        <p class="m-0 text-secondary">You will no longer be able to use it. Setups of yours that use it must be removed first.</p>
        {#if removeError}<p class="m-0 text-danger" role="alert">{removeError}</p>{/if}
      </div>
      {#snippet footer()}
        <Button variant="secondary" onclick={() => { removing = null; }} disabled={removeBusy}>Cancel</Button>
        <Button variant="danger" onclick={() => void remove()} aria-busy={removeBusy}>{removeBusy ? 'Removing…' : 'Remove'}</Button>
      {/snippet}
    </Sheet>
  {/if}
</section>
