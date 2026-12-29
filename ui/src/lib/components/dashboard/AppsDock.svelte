<script lang="ts">
  import Plus from 'lucide-svelte/icons/plus';

  import AppIcon from '$lib/components/packages/AppIcon.svelte';
  import AppTile from '$lib/components/packages/AppTile.svelte';
  import HealthDot from '$lib/components/packages/HealthDot.svelte';
  import Badge from '$lib/components/ui/Badge.svelte';
  import HScrollFrame from '$lib/components/ui/HScrollFrame.svelte';
  import '$lib/components/store/store.css';
  import { flip } from 'svelte/animate';
  import { hscroll } from '$lib/dashboard/hscroll';
  import { inOrder } from '$lib/dashboard/stable-order';
  import { createStableList, flipOptions } from '$lib/dashboard/stable-list.svelte';
  import { safeText } from '$lib/packages';
  import { packageStatusPresentation } from '$lib/status';
  import type { PackageConfigurationSummary } from '$lib/types/api';

  /** Launcher icons for the caller's apps, each with its own count of things that need them. */
  let { apps = [], class: className = '' } = $props<{ apps?: PackageConfigurationSummary[]; class?: string }>();

  const proposed = $derived(apps.filter((item: PackageConfigurationSummary) => item.app && item.status !== 'removed'));
  // A read that reorders the apps moves them only when nobody is looking.
  const list = createStableList(() => proposed.map((item: PackageConfigurationSummary) => item.id));
  const tiles = $derived(inOrder(proposed, (item: PackageConfigurationSummary) => item.id, list.keys));
</script>

{#if tiles.length}
  <HScrollFrame class={className}>
  <nav class="flex min-w-0 gap-3 py-1" aria-label="Apps" data-testid="dashboard-app-strip" use:hscroll use:list.attach>
    {#each tiles as item (item.id)}
      <div class="flex shrink-0" animate:flip={flipOptions()}>
      <AppTile id={item.id} title={item.title} entry={item.entry} class="w-[4.5rem] shrink-0" moreClass="left-0 top-0"
        anchorProps={{ title: item.status_detail ? safeText(item.status_detail) : item.title, 'data-testid': 'app-tile' }}
        linkClass="relative flex w-full flex-col items-center gap-1.5 rounded-xl p-1 text-center hover:bg-raised/60 focus-visible:outline focus-visible:outline-accent">
        <span class="relative">
          <AppIcon app={item.app} src={item.icon_url} class="store-icon h-12 w-12" />
          {#if item.health_status && item.health_status !== 'ok'}<HealthDot status={item.health_status} class="absolute -bottom-0.5 -right-0.5" />{/if}
        </span>
        {#if item.badge !== null && item.badge !== undefined}<Badge class="absolute right-2 top-0 min-w-5 justify-center border-transparent bg-accent px-1.5 py-0 tabular-nums text-on-accent">{item.badge} <span class="sr-only">need you</span></Badge>{/if}
        <span class="w-full truncate text-xs text-secondary">{item.title}</span>
        {#if item.status_line}<span class="line-clamp-2 w-full text-xs text-muted" data-testid="app-status-line">{item.status_line.text}</span>{/if}
        {#if item.status !== 'active'}<span class={`w-full truncate text-xs ${packageStatusPresentation(item.status).textClass}`}>{packageStatusPresentation(item.status).icon} {packageStatusPresentation(item.status).label}</span>{/if}
        {#if item.status === 'active'}<span class="sr-only">Active</span>{/if}
      </AppTile>
      </div>
    {/each}
    <a href="/apps" class="flex w-[4.5rem] shrink-0 flex-col items-center gap-1.5 rounded-xl p-1 text-center hover:bg-raised/60 focus-visible:outline focus-visible:outline-accent" data-testid="dashboard-apps-more">
      <span class="flex h-12 w-12 items-center justify-center rounded-2xl border border-dashed border-control-border text-muted" aria-hidden="true"><Plus class="h-5 w-5" /></span>
      <span class="text-xs text-secondary">More</span>
    </a>
  </nav>
  </HScrollFrame>
{/if}
