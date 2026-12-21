<script lang="ts">
  import { onMount } from 'svelte';
  import ChevronRight from 'lucide-svelte/icons/chevron-right';

  import Button from '$lib/components/ui/Button.svelte';
  import Card from '$lib/components/ui/Card.svelte';
  import HomeSectionHeader from './HomeSectionHeader.svelte';
  import { api } from '$lib/api/client';
  import { useSectionConnectivity } from '$lib/connectivity-section.svelte';
  import { hscroll } from '$lib/dashboard/hscroll';
  import { formatResets, usageProviders, type UsageLimit } from '$lib/dashboard/home';
  import { HOME_ROW } from '$lib/dashboard/row-style';
  import { providerMonitoring, publishProviderMonitors } from '$lib/provider-monitor';
  import { auth } from '$lib/stores/auth';
  import { readSnapshot, trackInitialLoad, writeSnapshot } from '$lib/dashboard/snapshot';
  import { usageAnalyticsEnabled } from '$lib/system';
  import type { ProviderMonitor } from '$lib/types/api';

  // Quota history lives on the Usage page; without usage analytics the provider settings show the same windows.
  const detailsHref = $derived($usageAnalyticsEnabled ? '/usage' : '/settings?tab=providers');

  /**
   * Quota of every provider that reports one: a line per provider with its most used window, opening
   * to all its windows (5-hour, weekly, per model, …). Owns the provider monitor poll;
   * `onMonitorChange` fires when a provider's health or alert state changed so the issue list can reload.
   */
  let { onMonitorChange = () => {}, class: className = '' } = $props<{ onMonitorChange?: () => void; class?: string }>();

  // The last visit's quota paints at once; the read below revalidates it.
  const remembered = readSnapshot<ProviderMonitor[]>(auth.getSnapshot().user?.email, 'usage');
  let providers = $state<ProviderMonitor[]>(remembered ?? []);
  let loaded = $state(remembered !== null);
  let providerError = $state('');
  let signature = '';
  let expanded = $state<string[]>([]);
  const net = useSectionConnectivity({ hasError: () => Boolean(providerError), retry: () => refresh() });
  const entries = $derived(usageProviders(providers.map((provider) => $providerMonitoring[provider.provider_id] ?? provider)));

  async function refresh(): Promise<void> {
    const owner = auth.getSnapshot().user?.email;
    try {
      const values = await api.llmProviders.monitorList();
      if (owner !== auth.getSnapshot().user?.email) return;
      const next = JSON.stringify(values.map((value) => [value.provider_id, value.checked_at, value.alert_severity, value.error]));
      if (signature !== next) { signature = next; onMonitorChange(); }
      providers = values;
      writeSnapshot(owner, 'usage', values);
      publishProviderMonitors(values);
      providerError = '';
    } catch {
      if (owner === auth.getSnapshot().user?.email) providerError = 'Provider status unavailable.';
    } finally {
      loaded = true;
    }
  }

  function toggle(id: string): void {
    expanded = expanded.includes(id) ? expanded.filter((item) => item !== id) : [...expanded, id];
  }

  const percent = (value: number): string => `${Math.round(value)}%`;
  const barTone = (value: number): string => (value > 85 ? 'bg-danger' : value > 65 ? 'bg-warning' : 'bg-secondary/70');
  const resets = (limit: UsageLimit): string => (limit.resetsAt ? `resets ${formatResets(limit.resetsAt)}` : '');

  onMount(() => {
    trackInitialLoad(refresh());
    const timer = window.setInterval(() => { if (!document.hidden) void refresh(); }, 60_000);
    const resume = () => { if (!document.hidden) void refresh(); };
    document.addEventListener('visibilitychange', resume);
    return () => { window.clearInterval(timer); document.removeEventListener('visibilitychange', resume); };
  });
</script>

{#snippet bar(limit: UsageLimit)}
  <span class="h-1.5 w-16 shrink-0 overflow-hidden rounded-full bg-inset md:w-24" role="progressbar" aria-label={`${limit.provider} ${limit.window} usage`}
    aria-valuemin="0" aria-valuemax="100" aria-valuenow={Math.round(limit.usedPercent)}>
    <span class={`block h-full rounded-full ${barTone(limit.usedPercent)}`} style={`width: ${limit.usedPercent}%`}></span>
  </span>
{/snippet}

{#snippet summary(title: string, limit: UsageLimit, detail: string)}
  <span class="min-w-0 flex-1" use:hscroll>
    <span class="block whitespace-nowrap text-sm font-medium text-strong">{title}</span>
    <span class="block whitespace-nowrap text-xs text-muted">{detail}</span>
  </span>
  {@render bar(limit)}
  <span class="w-10 shrink-0 text-right text-sm tabular-nums text-strong">{percent(limit.usedPercent)}</span>
{/snippet}

{#if entries.length || (providerError && !net.hideErrors && loaded)}
  <section class={`min-w-0 ${className}`} aria-label="Provider usage" data-testid="dashboard-providers">
    <HomeSectionHeader title="Usage" href={detailsHref} linkLabel="Details" linkTestId="dashboard-usage-details" />
    <Card class="min-w-0 overflow-hidden">
      {#if entries.length}
        <ul class="divide-y divide-separator" data-testid="dashboard-usage-list">
          {#each entries as provider (provider.id)}
            {@const open = expanded.includes(provider.id)}
            {@const several = provider.windows.length > 1}
            {@const detail = [provider.top.window, resets(provider.top)].filter(Boolean).join(' · ')}
            <li data-testid="dashboard-usage-provider">
              {#if several}
                <Button variant="ghost" size="inline" aria-expanded={open} aria-controls={`usage-windows-${provider.id}`} data-testid="dashboard-usage-toggle"
                  class={`${HOME_ROW} w-full`} onclick={() => toggle(provider.id)}>
                  <ChevronRight class={`h-4 w-4 shrink-0 text-quiet transition-transform ${open ? 'rotate-90' : ''}`} aria-hidden="true" />
                  {@render summary(provider.name, provider.top, detail)}
                </Button>
              {:else}
                <div class="flex min-h-14 min-w-0 items-center gap-3 px-3 py-2">
                  <span class="h-4 w-4 shrink-0" aria-hidden="true"></span>
                  {@render summary(provider.name, provider.top, detail)}
                </div>
              {/if}
              {#if open}
                <ul id={`usage-windows-${provider.id}`} class="divide-y divide-separator border-t border-separator bg-inset/40" data-testid="dashboard-usage-windows">
                  {#each provider.windows as limit (limit.key)}
                    <li class="flex min-h-12 min-w-0 items-center gap-3 py-2 pl-10 pr-3" data-testid="dashboard-usage-limit">
                      {@render summary(limit.window, limit, resets(limit))}
                    </li>
                  {/each}
                </ul>
              {/if}
            </li>
          {/each}
        </ul>
      {/if}
      {#if providerError && !net.hideErrors}
        <Button variant="ghost" size="sm" class="w-full justify-start rounded-none text-warning" onclick={() => void refresh()}>{providerError} Retry</Button>
      {/if}
    </Card>
  </section>
{/if}
