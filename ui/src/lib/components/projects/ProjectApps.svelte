<script lang="ts">
  import AppIcon from '$lib/components/packages/AppIcon.svelte';
  import AppTile from '$lib/components/packages/AppTile.svelte';
  import HealthDot from '$lib/components/packages/HealthDot.svelte';
  import { packageHealthPresentation } from '$lib/status';
  import type { ProjectApp } from '$lib/types/api';
  import '$lib/components/store/store.css';

  /** The apps of a project that the person can read, and the way to set up another one in it. */
  let { projectId, apps, canSetUp }: { projectId: string; apps: ProjectApp[]; canSetUp: boolean } = $props();
</script>

<section class="min-w-0 space-y-4" aria-label="Project apps">
  <div class="flex flex-wrap items-start justify-between gap-3">
    <div>
      <h2 class="text-lg font-semibold text-strong">Apps</h2>
      <p class="text-sm text-muted">Apps set up in this project. Everyone in the project can see them; only the person who set one up can change it.</p>
    </div>
    {#if canSetUp}
      <a href={`/store?project=${encodeURIComponent(projectId)}`} data-testid="project-set-up-app"
        class="inline-flex min-h-[40px] items-center rounded-xl bg-accent px-4 py-2 text-sm font-medium text-on-accent hover:bg-accent-hover md:min-h-[36px]">Set up an app in this project</a>
    {/if}
  </div>

  {#if apps.length}
    <ul class="grid grid-cols-[repeat(auto-fill,minmax(8.5rem,1fr))] gap-2 sm:gap-4" aria-label="Apps in this project">
      {#each apps as app (app.configuration_id)}
        {@const health = packageHealthPresentation(app.health_status)}
        <li class="min-w-0">
          <AppTile id={app.configuration_id} title={app.title} entry={app.entry} class="h-full"
            anchorProps={{ 'data-testid': 'project-app' }}
            linkClass="flex h-full flex-col items-center gap-2 rounded-2xl p-3 text-center hover:bg-raised/60 focus-visible:outline focus-visible:outline-accent">
            <span class="relative">
              <AppIcon src={app.icon_url} class="store-icon h-16 w-16 sm:h-20 sm:w-20" />
              <HealthDot status={app.health_status} class="absolute -bottom-1 -right-1" />
            </span>
            <span class="line-clamp-2 w-full text-sm font-medium text-foreground [overflow-wrap:anywhere]">{app.title}</span>
            {#if app.health_status !== 'ok'}<span class={`w-full text-xs ${health.textClass}`}>{health.icon} {health.label}</span>{/if}
          </AppTile>
        </li>
      {/each}
    </ul>
  {:else}
    <p class="m-0 text-sm text-muted">No apps are set up in this project yet.</p>
  {/if}
</section>
