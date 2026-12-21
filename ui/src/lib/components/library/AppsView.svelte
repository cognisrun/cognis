<script lang="ts">
  import { api } from '$lib/api/client';
  import AppIcon from '$lib/components/packages/AppIcon.svelte';
  import AppTile from '$lib/components/packages/AppTile.svelte';
  import Badge from '$lib/components/ui/Badge.svelte';
  import Button from '$lib/components/ui/Button.svelte';
  import Panel from '$lib/components/ui/Panel.svelte';
  import StatusBadge from '$lib/components/ui/StatusBadge.svelte';
  import { kindLabel, planFailure, resourceHref, resourceTitle } from '$lib/packages';
  import { packageStatusPresentation } from '$lib/status';
  import type { PackageConfigurationDetail, PackageResourceOverview } from '$lib/types/api';

  /** Package configurations with the documents their ledger holds. */
  const documentKinds = ['rich_document', 'duckdb_artifact', 'data_artifact'];

  let configurations = $state<PackageConfigurationDetail[] | null>(null);
  // Resource titles by package; a missing entry only costs the friendly names.
  let overviews = $state<Record<string, PackageResourceOverview[]>>({});
  // Project names are decoration: without them a project app has no chip.
  let projects = $state<Record<string, string>>({});
  let error = $state('');
  let attempt = $state(0);

  $effect(() => {
    void attempt;
    let cancelled = false;
    configurations = null; error = '';
    (async () => {
      const summaries = (await api.packages.configurations()).filter((item) => item.status !== 'removed');
      const details = await Promise.all(summaries.map((item) => api.packages.configuration(item.id)));
      const packages = [...new Set(details.map((item) => item.package_id))];
      const titles = await Promise.all(packages.map((id) => api.packages.detail(id).then((item) => [id, item.resources] as const).catch(() => null)));
      if (cancelled) return;
      overviews = Object.fromEntries(titles.filter((item) => item !== null));
      configurations = details;
      if (details.some((item) => item.project_id)) {
        void api.projects.list()
          .then((list) => { if (!cancelled) projects = Object.fromEntries(list.map((project) => [project.project_id, project.name])); })
          .catch(() => undefined);
      }
    })().catch((caught) => { if (!cancelled) error = `Apps could not be loaded: ${planFailure(caught).message}`; });
    return () => { cancelled = true; };
  });
</script>

<div class="min-w-0 space-y-3" role="tabpanel" id="library-kind-panel-apps" aria-labelledby="library-kind-tab-apps" data-testid="library-apps">
  {#if error}
    <p class="text-sm text-danger" role="alert">{error}</p>
    <Button variant="secondary" size="sm" onclick={() => { attempt += 1; }}>Retry</Button>
  {:else if !configurations}
    <p class="p-2 text-sm text-muted" role="status">Loading apps…</p>
  {:else if !configurations.length}
    <p class="p-2 text-sm text-muted">No apps yet. <a href="/store" class="text-accent hover:underline">Browse the Store</a> to set one up.</p>
  {:else}
    {#each configurations as configuration (configuration.id)}
      {@const documents = configuration.resources.filter((resource) => documentKinds.includes(resource.kind))}
      <Panel title={configuration.title}>
        {#snippet actions()}
          {#if configuration.project_id && projects[configuration.project_id]}<span data-testid="app-project" class="max-w-40 truncate"><Badge>{projects[configuration.project_id]}</Badge></span>{/if}
          <StatusBadge status={configuration.status} presentation={packageStatusPresentation(configuration.status)} />
          <AppTile id={configuration.id} title={configuration.title} entry={configuration.entry} class="pr-9" moreClass="right-0 top-1/2 -translate-y-1/2"
            linkClass="text-sm text-accent hover:underline">Open app<span class="sr-only"> {configuration.title}</span></AppTile>
        {/snippet}
        <div class="flex min-w-0 items-start gap-3">
          <AppIcon app={configuration.app} src={configuration.icon_url} class="h-9 w-9" />
          {#if documents.length}
            <ul class="min-w-0 flex-1 divide-y divide-separator" aria-label={`Documents of ${configuration.title}`}>
              {#each documents as document (document.key)}
                {@const href = resourceHref(document)}
                <li class="flex min-w-0 flex-wrap items-baseline justify-between gap-x-3 py-1.5" data-testid="app-document">
                  {#if href}<a {href} class="min-w-0 text-sm font-medium text-accent hover:underline [overflow-wrap:anywhere]">{resourceTitle(document, overviews[configuration.package_id])}</a>
                  {:else}<span class="min-w-0 text-sm text-foreground [overflow-wrap:anywhere]">{resourceTitle(document, overviews[configuration.package_id])}</span>{/if}
                  <span class="text-xs text-muted">{kindLabel(document.kind)}</span>
                </li>
              {/each}
            </ul>
          {:else}
            <p class="text-sm text-muted">No documents yet.</p>
          {/if}
        </div>
      </Panel>
    {/each}
  {/if}
</div>
