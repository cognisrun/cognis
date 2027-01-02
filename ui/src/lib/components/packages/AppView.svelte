<script lang="ts">
  import { onDestroy, onMount } from 'svelte';
  import { goto } from '$app/navigation';
  import { api } from '$lib/api/client';
  import Badge from '$lib/components/ui/Badge.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import Panel from '$lib/components/ui/Panel.svelte';
  import StatusBadge from '$lib/components/ui/StatusBadge.svelte';
  import { libraryHref } from '$lib/library';
  import { kindLabel, managedByText, planFailure, resourceHref, resourceTitle, safeText } from '$lib/packages';
  import { documentLink } from '$lib/share-links';
  import { packageStatusPresentation } from '$lib/status';
  import { appUpdateVersion } from '$lib/store-lifecycle';
  import { auth } from '$lib/stores/auth';
  import type { PackageConfigurationDetail, PackageDetail, PackageLedgerResource, PackagePlan, StoreListing } from '$lib/types/api';
  import AppIcon from './AppIcon.svelte';
  import HealthCard from './HealthCard.svelte';
  import PlanFlow from './PlanFlow.svelte';
  import PlanReview from './PlanReview.svelte';
  import '$lib/components/store/store.css';

  let { configurationId }: { configurationId: string } = $props();

  let configuration = $state<PackageConfigurationDetail | null>(null);
  let detail = $state<PackageDetail | null>(null);
  let error = $state('');
  let flow = $state<'settings' | 'remove' | 'approve' | null>(null);
  let checking = $state(false);
  let checkError = $state('');
  // Store data is decoration here: without it the header has no icon image and no update chip.
  let listing = $state<StoreListing | null>(null);
  const updateVersion = $derived(configuration && appUpdateVersion(listing, configuration));
  // Agent display names for the resources that belong to one; an agent in no list is "an agent", never its ID.
  let ownAgentNames = $state<ReadonlyMap<string, string>>(new Map());
  // A project app shows its project, and the project's agents are named for people who do not own them.
  let projectName = $state('');
  let projectAgentNames = $state<ReadonlyMap<string, string>>(new Map());
  const agentNames = $derived<ReadonlyMap<string, string>>(new Map([...projectAgentNames, ...ownAgentNames]));
  // Only the newest read of the configuration may replace what is shown.
  let generation = 0;
  let namesRequested = false;
  let projectRequested = false;
  // Only the person who set an app up changes it; everyone else in the project reads it.
  const canChange = $derived($auth.user?.role !== 'viewer' && configuration?.can_manage === true && configuration?.status !== 'removed');
  const managedBy = $derived(configuration ? managedByText(configuration) : null);
  // Schedules belong to the person who set the app up; a reader gets their names as text, not links that lead nowhere.
  const canOpenSchedules = $derived(configuration?.can_manage === true);
  const hrefOf = (resource: PackageLedgerResource): string | null => (resource.kind === 'schedule' && !canOpenSchedules ? null : resourceHref(resource));
  const entryTitle = $derived(configuration?.entry?.title
    ?? detail?.resources.find((item) => item.key === configuration?.app?.entry)?.title ?? 'document');
  // The person's own apps (local.*) have a source to export and import.
  const ownApp = $derived(configuration?.package_id.startsWith('local.') ?? false);
  // A plan made here for the person to review: an imported source's next version.
  let review = $state<{ title: string; plan: PackagePlan } | null>(null);
  let working = $state(false);
  let actionError = $state('');
  let dropping = $state(false);

  async function exportSource(): Promise<void> {
    if (working || !configuration) return;
    working = true; actionError = '';
    try {
      const exported = await api.packages.exportSource(configuration.package_id, configuration.package_version);
      const link = await api.artifacts.signedUrl(exported.artifact_id);
      location.assign(link.url);
    } catch (caught) {
      actionError = `Export failed: ${planFailure(caught).message}`;
    } finally {
      working = false;
    }
  }

  /** A dropped source file (.cognispkg) becomes the app's next version; its plan waits for review. */
  async function importSource(event: DragEvent): Promise<void> {
    event.preventDefault();
    dropping = false;
    const file = event.dataTransfer?.files?.[0];
    if (!file || working || !configuration || !ownApp || !canChange) return;
    working = true; actionError = '';
    try {
      const uploaded = await api.artifactDocuments.upload(file, file.name, []);
      const released = await api.packages.release({ package_id: configuration.package_id, source_artifact_id: uploaded.id });
      const mine = released.plans.find((item) => item.configuration_id === configuration?.id);
      if (mine?.plan) review = { title: `Version ${released.version}`, plan: mine.plan };
      else actionError = released.waiting_for_ok
        ? `Version ${released.version} needs your OK in the Store first.`
        : `Version ${released.version} is released. ${mine?.message ?? ''}`.trim();
    } catch (caught) {
      actionError = `Import failed: ${planFailure(caught).message}`;
    } finally {
      working = false;
    }
  }

  async function load(): Promise<void> {
    const mine = ++generation;
    error = '';
    try {
      const loaded = await api.packages.configuration(configurationId);
      detail = await api.packages.detail(loaded.package_id);
      if (mine !== generation) return;
      configuration = loaded;
      checkError = '';
      // The catalog only adds the icon and the update chip: the page does not wait for it.
      void api.store.catalog()
        .then((catalog) => { if (mine === generation) listing = catalog.listings.find((item) => item.package_id === loaded.package_id) ?? null; })
        .catch(() => undefined);
      if (!namesRequested) {
        namesRequested = true;
        // Names do not depend on which read of the configuration is newest.
        void api.agents.listAll()
          .then((agents) => { ownAgentNames = new Map(agents.map((agent) => [agent.agent_id, agent.display_name ?? agent.name])); })
          .catch(() => { namesRequested = false; });
      }
      if (loaded.project_id && !projectRequested) {
        projectRequested = true;
        void api.projects.detail(loaded.project_id)
          .then((project) => {
            projectName = project.name;
            projectAgentNames = new Map((project.agents ?? []).map((agent) => [agent.agent_id, agent.agent_display_name ?? agent.agent_name]));
          })
          .catch(() => { projectRequested = false; });
      }
    } catch (caught) {
      if (mine === generation) error = `The app could not be loaded: ${planFailure(caught).message}`;
    }
  }
  /**
   * Reads the configuration again; an integration first runs its checks (can it still reach the
   * service?). A failure stays in the health card and leaves the page as it is.
   */
  async function check(): Promise<void> {
    const mine = ++generation;
    checking = true;
    checkError = '';
    try {
      if (detail?.kind === 'integration' && canChange) await api.packages.runChecks(configurationId);
      const loaded = await api.packages.configuration(configurationId);
      if (mine === generation) configuration = loaded;
    } catch (caught) {
      if (mine === generation) checkError = `The health could not be checked: ${planFailure(caught).message}`;
    } finally {
      if (mine === generation) checking = false;
    }
  }
  let left = false;
  onDestroy(() => { left = true; });
  /** A link that names a button (its failed action's notification) goes on to the app's document, where the button is. */
  async function openButton(action: string): Promise<boolean> {
    // A failed read is reported by the page's own load.
    const entry = (await api.packages.configuration(configurationId).catch(() => null))?.entry;
    // The person left while the app was read: nothing may move them again.
    if (left) return true;
    if (!entry) return false;
    await goto(`${documentLink(entry.id)}?action=${encodeURIComponent(action)}`, { replaceState: true });
    return true;
  }
  onMount(async () => {
    const params = new URLSearchParams(location.search);
    const approve = params.get('approve') === '1';
    const action = params.get('action');
    if (action && await openButton(action)) return;
    void load().then(() => {
      if (approve && canChange && configuration?.needs_owner_approval) flow = 'approve';
    });
  });
</script>

<svelte:head><title>{configuration?.title ?? 'App'} · Cognis</title></svelte:head>
<section
  class="mx-auto w-full max-w-4xl space-y-6 px-4 py-6 sm:px-7 sm:py-8"
  class:ring-2={dropping}
  aria-label="App"
  ondragover={(event) => { if (ownApp && canChange) { event.preventDefault(); dropping = true; } }}
  ondragleave={() => { dropping = false; }}
  ondrop={(event) => void importSource(event)}
>
  {#if error}
    <p class="text-sm text-danger" role="alert">{error}</p>
    <Button variant="secondary" size="sm" onclick={() => void load()}>Retry</Button>
  {:else if !configuration}
    <p class="text-sm text-muted" role="status">Loading app…</p>
  {:else}
    <header class="flex min-w-0 flex-wrap items-start gap-4 sm:gap-5" data-testid="app-header">
      <AppIcon app={configuration.app} src={listing?.icon_url} class="store-icon h-16 w-16 sm:h-20 sm:w-20" />
      <div class="min-w-0 flex-1">
        <h1 class="text-2xl font-semibold tracking-tight text-strong [overflow-wrap:anywhere] sm:text-3xl">{configuration.title}</h1>
        <p class="mt-1 flex flex-wrap items-center gap-x-1.5 gap-y-1 text-sm text-muted">
          <a href={`/store/${configuration.package_id}`} class="text-accent hover:underline">{configuration.package_name}</a>
          <span>·&nbsp;{configuration.package_version}</span>
          {#if listing?.update_available && $auth.user?.role === 'viewer'}
            <span class="ml-1 text-xs text-info" data-testid="app-update">Version {listing.latest_version} is available</span>
          {:else if updateVersion && $auth.user?.role !== 'viewer'}
            <a href={`/store/${configuration.package_id}`} class="store-pill strong ml-1 !min-h-7 px-3 text-xs" data-testid="app-update">Update to {updateVersion}</a>
          {/if}
        </p>
        <div class="mt-2 flex flex-wrap items-center gap-2">
          <StatusBadge status={configuration.status} presentation={packageStatusPresentation(configuration.status)} />
          {#if configuration.badge}<Badge class="border-warning-border text-warning">{configuration.badge} need you</Badge>{/if}
          {#if projectName}<span data-testid="app-project"><Badge>{projectName}</Badge></span>{/if}
        </div>
        {#if managedBy}<p class="mt-2 text-sm text-muted" data-testid="managed-by">{managedBy}</p>{/if}
      </div>
      {#if configuration.entry}
        <a href={libraryHref(configuration.entry)} data-testid="app-entry" class="store-pill strong large max-w-full !whitespace-normal text-center [overflow-wrap:anywhere]">
          Open {entryTitle}
        </a>
      {/if}
    </header>

    <HealthCard health={configuration.health} canChange={canChange && !flow} {canOpenSchedules} {checking} error={checkError} onCheck={() => void check()} onPlanAgain={() => { flow = 'settings'; }} onApprove={() => { flow = 'approve'; }} />

    {#if configuration.status === 'needs_attention' && !configuration.health.issues.some((issue) => issue.code === 'apply_failed')}
      <div class="rounded-xl border border-warning-border bg-warning-subtle p-4" role="alert" data-testid="needs-attention">
        <h2 class="m-0 text-sm font-semibold text-warning">Needs attention</h2>
        <p class="mt-1 text-sm text-foreground">{configuration.status_detail ? safeText(configuration.status_detail, 600) : 'The last change did not finish.'}</p>
        {#if canChange && flow !== 'settings'}
          <Button variant="secondary" size="sm" class="mt-3" onclick={() => { flow = 'settings'; }}>Review settings</Button>
        {/if}
      </div>
    {:else if configuration.status_detail && !configuration.health.issues.length}
      <p class="text-sm text-secondary">{safeText(configuration.status_detail, 600)}</p>
    {/if}

    {#if flow && detail}
      <Panel title={flow === 'settings' ? 'Settings' : flow === 'approve' ? 'Approve schedules' : 'Remove app'}>
        {#key flow}
          <PlanFlow kind={flow} {detail} {configuration} onClose={() => { flow = null; void load(); }} onApplied={() => void load()} />
        {/key}
      </Panel>
    {/if}

    <Panel title="What it set up">
      {#if configuration.resources.length}
        <ul class="divide-y divide-separator" aria-label="What it set up">
          {#each configuration.resources as resource (resource.key)}
            {@const href = hrefOf(resource)}
            <li class="flex min-w-0 flex-wrap items-baseline justify-between gap-x-4 gap-y-1 py-2" data-testid="app-resource">
              <span class="min-w-0 text-sm">
                {#if href}<a {href} class="font-medium text-accent hover:underline [overflow-wrap:anywhere]">{resourceTitle(resource, detail?.resources, agentNames)}</a>
                {:else}<span class="font-medium text-foreground [overflow-wrap:anywhere]">{resourceTitle(resource, detail?.resources, agentNames)}</span>{/if}
              </span>
              <span class="text-xs text-muted">{kindLabel(resource.kind)}</span>
            </li>
          {/each}
        </ul>
      {:else}
        <p class="text-sm text-muted">Nothing set up yet.</p>
      {/if}
    </Panel>

    {#if review}
      <Panel title={review.title}>
        {#key review.plan.plan_id}
          <PlanReview plan={review.plan} onApplied={() => { review = null; void load(); }} onDiscarded={() => { review = null; }} />
        {/key}
      </Panel>
    {/if}

    {#if actionError}<p class="text-sm text-danger" role="alert">{actionError}</p>{/if}

    {#if canChange && !flow && !review}
      <div class="flex flex-wrap gap-2">
        <Button variant="secondary" onclick={() => { flow = 'settings'; }}>Settings</Button>
        {#if ownApp}
          <Button variant="secondary" disabled={working} onclick={() => void exportSource()}>Export source</Button>
        {/if}
        <Button variant="danger" onclick={() => { flow = 'remove'; }}>Remove</Button>
      </div>
    {/if}
  {/if}
</section>
