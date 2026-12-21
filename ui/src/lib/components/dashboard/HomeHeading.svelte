<script lang="ts">
  import { dayStatusLine, greeting } from '$lib/dashboard/home';
  import { now as clock } from '$lib/stores/now';
  import type { PackageConfigurationSummary } from '$lib/types/api';

  /** The page heading: a greeting with the date and time, kept current by the app's one shared clock, and the day app's status line. */
  let { apps = [], class: className = '' } = $props<{ apps?: PackageConfigurationSummary[]; class?: string }>();

  const now = $derived(new Date($clock));
  const dateLabel = $derived(`${now.toLocaleDateString(undefined, { weekday: 'long', day: 'numeric', month: 'long' })} · ${
    now.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })}`);
  const today = $derived(dayStatusLine(apps));
</script>

<header class={`min-w-0 ${className}`}>
  <p class="text-sm text-muted" data-testid="home-date">{dateLabel}</p>
  <h1 class="text-xl font-semibold text-strong lg:text-2xl" data-testid="home-greeting">{greeting(now)}</h1>
  {#if today}<p class="mt-0.5 text-sm text-secondary" data-testid="home-day-status">Dnes: {today}</p>{/if}
</header>
