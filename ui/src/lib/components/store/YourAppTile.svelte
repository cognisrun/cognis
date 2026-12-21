<script lang="ts">
  import AppIcon from '$lib/components/packages/AppIcon.svelte';
  import AppTile from '$lib/components/packages/AppTile.svelte';
  import HealthDot from '$lib/components/packages/HealthDot.svelte';
  import Badge from '$lib/components/ui/Badge.svelte';
  import { needsAttention } from '$lib/store';
  import { auth } from '$lib/stores/auth';
  import { packageHealthPresentation } from '$lib/status';
  import type { PackageConfigurationSummary } from '$lib/types/api';
  import './store.css';

  /** One of the person's apps: the icon launches it, an Update badge leads to the app's update in the store. */
  let { app, updateHref = null, project = null, compact = false }: {
    app: PackageConfigurationSummary;
    /** The product page where the update waits; null when there is none. */
    updateHref?: string | null;
    /** The project name of a project app, when known. */
    project?: string | null;
    /** The narrower tile of the store's Your apps row. */
    compact?: boolean;
  } = $props();

  const health = $derived(packageHealthPresentation(app.health_status));
</script>

<div class="relative flex h-full flex-col items-center">
  <AppTile id={app.id} title={app.title} entry={app.entry} class="w-full flex-1" moreClass="left-0 top-0"
    anchorProps={{ 'data-testid': 'app-tile', 'data-attention': String(needsAttention(app)) }}
    linkClass={`flex h-full flex-col items-center gap-2 rounded-2xl text-center hover:bg-raised/60 focus-visible:outline focus-visible:outline-accent ${compact ? 'p-1.5' : 'p-3'}`}>
    <span class="relative">
      <AppIcon app={app.app} src={app.icon_url} class={`store-icon ${compact ? 'h-14 w-14 sm:h-16 sm:w-16' : 'h-16 w-16 sm:h-20 sm:w-20'}`} />
      <HealthDot status={app.health_status} class="absolute -bottom-1 -right-1" />
      {#if app.badge && !updateHref}<Badge class="absolute -right-2 -top-2 min-w-5 justify-center border-transparent bg-accent px-1.5 py-0 tabular-nums text-on-accent">{app.badge} <span class="sr-only">need you</span></Badge>{/if}
    </span>
    <span class={`line-clamp-2 w-full font-medium text-foreground [overflow-wrap:anywhere] ${compact ? 'text-xs sm:text-sm' : 'text-sm'}`}>{app.title}</span>
    {#if app.health_status !== 'ok'}<span class={`w-full text-xs ${health.textClass}`}>{health.icon} {app.status === 'needs_attention' ? 'Needs attention' : health.label}</span>{/if}
    {#if project}<Badge class="max-w-full truncate">{project}</Badge>{/if}
  </AppTile>
  {#if app.needs_owner_approval && app.can_manage && $auth.user?.role !== 'viewer'}
    <a href={`/apps/${app.id}?approve=1`} class="store-pill strong text-xs">Approve</a>
  {/if}
  {#if updateHref}
    <a href={updateHref} class="store-pill strong absolute -top-1 right-0 z-[1] !min-h-6 !min-w-0 px-2 py-0 text-[0.6875rem] leading-4"
      aria-label={`Update ${app.title}`} data-testid="app-tile-update">Update</a>
  {/if}
</div>
