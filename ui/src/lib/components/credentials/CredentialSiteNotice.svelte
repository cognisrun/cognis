<script lang="ts">
  import type { CredentialRequestSite } from '$lib/types/api';

  /** The site that a value typed below will be bound to. An agent chose it, so it is always shown in full. */
  let { site } = $props<{ site: CredentialRequestSite }>();
</script>

{#snippet names(sites: string[])}
  {#each sites as name (name)}
    <span class="block break-all font-medium text-strong">{name}</span>
  {:else}
    <span class="block font-medium text-strong">no site</span>
  {/each}
{/snippet}

<div
  class={`rounded-2xl border bg-surface px-4 py-3 text-sm ${site.previous ? 'border-danger-border' : 'border-separator'}`}
  data-testid="credential-site-notice"
>
  {#if site.previous}
    <p class="font-medium text-danger">This changes the site of a stored credential</p>
    <dl class="mt-2 grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1">
      <dt class="text-secondary">From</dt>
      <dd>{@render names(site.previous)}</dd>
      <dt class="text-secondary">To</dt>
      <dd>{@render names(site.sites)}</dd>
    </dl>
  {:else}
    <p class="text-secondary">What you enter is for this site</p>
    <div class="mt-1">{@render names(site.sites)}</div>
  {/if}
</div>
